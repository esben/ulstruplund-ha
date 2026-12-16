"""Interpret the main screen of a Twin Heat pellet boiler's display.

The main screen shows, for example:

    Træpiller Drift  34%
    ▶Temperatur   72.4°C
     O2           12.1%
     Aktuel puls  0.31s

The first line is the operating state and output, then the boiler
temperature, the oxygen in the flue gas, and the current feed pulse. The
"▶" is the menu cursor. The font draws "O" and "0" alike, so "O2" reads as
"02".
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .display_reader import COLS, ROWS, UNKNOWN, Reading

VALUE_START = 13
VALUE_ALPHABET = "0123456789.-%°Cs "

# Labels must match this fraction of their characters; unclear cells match.
MIN_LABEL_MATCH = 0.8


@dataclass(frozen=True)
class BoilerStatus:
    """Values read from the boiler's main screen; None when unclear."""

    state: str | None
    output: int | None
    temperature: float | None
    oxygen: float | None
    feed_pulse: float | None

    @property
    def complete(self) -> bool:
        """Whether all values were read."""
        return None not in (
            self.state,
            self.output,
            self.temperature,
            self.oxygen,
            self.feed_pulse,
        )


def _label_matches(text: str, label: str) -> bool:
    """Whether the start of text is label, allowing unclear cells."""
    text = text.lstrip("▶ ")
    if len(text) < len(label):
        return False
    same = sum(t in (l, UNKNOWN) for t, l in zip(text, label, strict=False))
    known = sum(t != UNKNOWN for t in text[: len(label)])
    return same >= MIN_LABEL_MATCH * len(label) and known >= len(label) / 2


def _value(reading: Reading, row: int, pattern: str) -> str | None:
    text = reading.text(row, VALUE_START, COLS, VALUE_ALPHABET).strip()
    if match := re.fullmatch(pattern, text):
        return match.group(1)
    return None


def _line(reading: Reading, label: str) -> int | None:
    """The row whose text starts with the label."""
    for row in range(ROWS):
        if _label_matches(reading.text(row, 0, VALUE_START), label):
            return row
    return None


def parse(reading: Reading) -> BoilerStatus | None:
    """The boiler's values, or None if the main screen is not shown."""
    if reading.errors is None:
        return None
    rows = {
        "temperature": _line(reading, "Temperatur"),
        "oxygen": _line(reading, "02"),
        "feed_pulse": _line(reading, "Aktuel puls"),
    }
    if all(row is None for row in rows.values()):
        return None

    def number(key: str, pattern: str) -> float | None:
        if (row := rows[key]) is None:
            return None
        value = _value(reading, row, pattern)
        return float(value) if value is not None else None

    # The state and output are on the line above the temperature.
    state = output = None
    if (row := rows["temperature"]) is not None and row > 0:
        label = reading.text(row - 1, 0, VALUE_START + 2).strip()
        if label and UNKNOWN not in label:
            state = label
        text = reading.text(row - 1, VALUE_START + 2, COLS, VALUE_ALPHABET).strip()
        if match := re.fullmatch(r"(\d{1,3})%", text):
            output = int(match.group(1))

    return BoilerStatus(
        state=state,
        output=output,
        temperature=number("temperature", r"(-?\d{1,3}\.\d)°C"),
        oxygen=number("oxygen", r"(\d{1,2}\.\d)%"),
        feed_pulse=number("feed_pulse", r"(\d{1,2}\.\d\d)s"),
    )
