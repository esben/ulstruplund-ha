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

# State lines seen on the display, as shown. A line with unclear cells is
# taken to be one of these when it fits its glyphs well enough: lines with
# the state read clearly fit with a mean error of at most 0.10 and a cell
# error of at most 0.19, other lines no better than 0.15 and 0.43.
KNOWN_STATES = (
    "Træpiller Drift",
    "Træpiller Opstart",
    # Running, but holding back when there is little demand
    "Træpiller Pause",
    "Træpiller Stoppet",
    "** Renser Brænder **",
    "*  Min temp, Stop  *",
    # The magazine's lid open, while refilling
    "FEJL: Sikkerhed",
)
MAX_STATE_ERROR = 0.12
MAX_STATE_CELL_ERROR = 0.3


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


def _value(
    reading: Reading, row: int, start: int, number: str, unit: str
) -> str | None:
    """The number followed by the unit in the row's field.

    Unclear cells separated from the value by a blank are ignored: they are
    specks, not part of the value. So is anything after the unit, which ends
    the value. The unit's last character may be unclear, as the unit is known
    from the label; then the value must end there.
    """
    text = reading.text(row, start, COLS, VALUE_ALPHABET)
    clear = re.escape(unit)
    unclear = re.escape(unit[:-1]) + re.escape(UNKNOWN)
    pattern = rf"(?:.* )?({number})(?:{clear}.*|{unclear}(?: .*)?)"
    if match := re.fullmatch(pattern, f" {text} "):
        return match.group(1)
    return None


def _line(reading: Reading, label: str) -> int | None:
    """The row whose text starts with the label, after the cursor column."""
    for row in range(ROWS):
        if _label_matches(reading.text(row, 1, VALUE_START), label):
            return row
    return None


def _state(reading: Reading, row: int, end: int) -> str | None:
    """The state in the row's first end cells, without decoration."""
    # A known state that fits is taken even when the text reads clearly, as
    # a letter lost to a speck can make it read as another, unknown text. The
    # best fit wins: the font's glyphs are so alike that, say, "Træpiller
    # Drift" also fits "Træpiller Opstart" within the limits.
    fits = []
    for known in KNOWN_STATES:
        if len(known) > end:
            continue
        # The font draws "O" as "0"
        errors = reading.match_errors(row, 0, known.replace("O", "0").ljust(end))
        if (
            errors is not None
            and errors.mean() <= MAX_STATE_ERROR
            and errors.max() <= MAX_STATE_CELL_ERROR
        ):
            fits.append((errors.mean(), known))
    if fits:
        return min(fits)[1].strip(" *")
    text = reading.text(row, 0, end)
    if UNKNOWN in text:
        return None
    return text.strip(" *") or None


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
    # The short O2 label is easily lost to a speck; it is between the others.
    if rows["oxygen"] is None and rows["temperature"] is not None:
        if rows["feed_pulse"] == rows["temperature"] + 2:
            rows["oxygen"] = rows["temperature"] + 1

    def number(key: str, pattern: str, unit: str) -> float | None:
        if (row := rows[key]) is None:
            return None
        value = _value(reading, row, VALUE_START, pattern, unit)
        return float(value) if value is not None else None

    # The state and output are on the line above the temperature; some
    # states take the whole line, without the output.
    state = output = None
    if (row := rows["temperature"]) is not None and row > 0:
        if value := _value(reading, row - 1, VALUE_START + 2, r"\d{1,3}", "%"):
            output = int(value)
            state = _state(reading, row - 1, VALUE_START + 2)
        else:
            state = _state(reading, row - 1, COLS) or _state(
                reading, row - 1, VALUE_START + 2
            )

    return BoilerStatus(
        state=state,
        output=output,
        temperature=number("temperature", r"-?\d{1,3}\.\d", "°C"),
        oxygen=number("oxygen", r"\d{1,2}\.\d", "%"),
        feed_pulse=number("feed_pulse", r"\d{1,2}\.\d\d", "s"),
    )
