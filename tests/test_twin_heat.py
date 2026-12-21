"""Tests for parsing the Twin Heat boiler's main screen."""

import numpy as np
import pytest

from custom_components.ulstruplund.display_reader import (
    _GLYPHS,
    COLS,
    ROWS,
    Reading,
    Status,
)
from custom_components.ulstruplund.twin_heat import parse

VALUES = ["▶Temperatur   72.4°C", " 02           12.1% ", " Aktuel puls  0.31s "]


def reading(state_line: str) -> Reading:
    """A clear reading of the main screen with the given state line."""
    lines = [state_line, *VALUES]
    errors = np.ones((ROWS, COLS, len(_GLYPHS)))
    for row, line in enumerate(lines):
        for col, ch in enumerate(line):
            errors[row, col, _GLYPHS.index(ch)] = 0.0
    return Reading(Status.OK, None, errors)


def test_clear_state():
    boiler = parse(reading("Træpiller Drift  34%"))
    assert (boiler.state, boiler.output) == ("Træpiller Drift", 34)


def test_state_taking_the_whole_line():
    boiler = parse(reading("** Renser Brænder **"))
    assert (boiler.state, boiler.output) == ("Renser Brænder", None)
    assert boiler.temperature == 72.4


@pytest.mark.parametrize("cells", [{0: 0.1}, {0: 0.1, 6: 0.15, 7: 0.12, 8: 0.1}])
def test_known_state_with_unclear_cells(cells):
    boiler = parse(_unclear("Træpiller Drift  34%", cells))
    assert boiler.state == "Træpiller Drift"


def test_unclear_cells_must_fit_the_known_state():
    boiler = parse(_unclear("Træpiller Drift  34%", {1: 0.5, 2: 0.5}))
    assert boiler.state is None
    assert boiler.output == 34


def test_state_without_output():
    """An unclear output does not lose the state."""
    boiler = parse(_unclear("Træpiller Drift  34%", {17: 0.1}))
    assert (boiler.state, boiler.output) == ("Træpiller Drift", None)


def _unclear(line: str, cells: dict[int, float]) -> Reading:
    """A reading of line where the given cells are unclear: their glyph fits
    with the given error, and another glyph almost as well."""
    result = reading(line)
    assert result.errors is not None
    for col, error in cells.items():
        shown = _GLYPHS.index(line[col])
        other = _GLYPHS.index("8" if line[col] != "8" else "0")
        result.errors[0, col, shown] = error
        result.errors[0, col, other] = error + 0.01
    assert all(result.text(0)[col] == "?" for col in cells)
    return result
