"""Read the text on a 4x20 dot-matrix LCD from a camera image.

The reader finds the display in every image, so it copes with the camera
being moved, and tells when the display is not fully visible:

1. Find the LCD window by its green colour and fit its four edges.
2. Place the character grid at its known position in the window, then refine
   it so that the blank dot columns and rows between the characters fall on
   light pixels.
3. Sample the 5x7 dots of every character, measured relative to the local
   background so that uneven light does not matter, and match them against
   the font.

Each character cell is CELL_W x CELL_H dots: a GLYPH_W x GLYPH_H glyph in the
top left corner, and blank dots to the right and below it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import numpy as np
from PIL import Image, ImageFilter

COLS = 20
ROWS = 4
CELL_W = 6
CELL_H = 9
GLYPH_W = 5
GLYPH_H = 7

Point = tuple[float, float]
Quad = tuple[Point, Point, Point, Point]  # top left, top right, bottom left, bottom right

# The character grid's outer corners in the LCD window's own coordinates,
# where the window is the unit square.
GRID_IN_WINDOW: Quad = ((0.035, 0.083), (0.966, 0.068), (0.047, 0.955), (0.963, 0.960))

# Image size the window is searched in.
SEARCH_WIDTH = 480
# The window must cover at least this fraction of the image width.
MIN_WINDOW_WIDTH = 0.25
# Pixels the window must keep from the image edge, at SEARCH_WIDTH.
EDGE_MARGIN = 3
# Minimum darkness of lit dots relative to the background, in percent.
MIN_CONTRAST = 6.0
# Moves tried when fitting the grid, in dots.
FINE_STEPS = (1, 0.5, 0.25, 0.1)
# A hint is used without the window when at most this fraction of cells is
# unclear.
MAX_HINT_UNCLEAR = 0.1
# Further window candidates are only tried while more than this fraction of
# cells is unclear, as each one takes as long as the first.
GOOD_UNCLEAR = 0.05
# A cell matches a glyph when the mean squared error per dot is at most
# MAX_ERROR, and the next best glyph is at least MIN_MARGIN worse.
MAX_ERROR = 0.15
MIN_MARGIN = 0.02
# Limits of the contrast scale fitted per cell, relative to its segment.
MIN_SCALE = 0.6
MAX_SCALE = 1.5
UNKNOWN = "?"

# 5x7 glyphs, one string per dot row, "#" for a lit dot.
# Glyphs marked "unverified" have not been seen on the display yet; they are
# the shapes of the common 5x7 LCD font, which the verified ones match.
FONT: dict[str, tuple[str, ...]] = {
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    "0": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("#####", "...#.", "..#..", "...#.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": ("..##.", ".#...", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
    ".": (".....", ".....", ".....", ".....", ".....", ".##..", ".##.."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),  # unverified
    "%": ("##...", "##..#", "...#.", "..#..", ".#...", "#..##", "...##"),
    "°": ("###..", "#.#..", "###..", ".....", ".....", ".....", "....."),
    "▶": (".#...", ".##..", ".###.", ".####", ".###.", ".##..", ".#..."),
    "*": (".....", "..#..", "#.#.#", ".###.", "#.#.#", "..#..", "....."),
    ",": (".....", ".....", ".....", ".....", ".##..", "..#..", ".#..."),
    ":": (".....", ".##..", ".##..", ".....", ".##..", ".##..", "....."),
    "A": (".###.", "#...#", "#...#", "#...#", "#####", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("###..", "#..#.", "#...#", "#...#", "#...#", "#..#.", "###.."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "J": ("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    # Not seen clearly yet ("Træpiller Pause"): the standard 5x7 glyph, as
    # all the letters that have been seen are.
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "a": (".....", ".....", ".###.", "....#", ".####", "#...#", ".####"),
    "d": ("....#", "....#", ".##.#", "#..##", "#...#", "#...#", ".####"),
    "e": (".....", ".....", ".###.", "#...#", "#####", "#....", ".###."),
    "f": ("..##.", ".#..#", ".#...", "###..", ".#...", ".#...", ".#..."),
    "h": ("#....", "#....", "#.##.", "##..#", "#...#", "#...#", "#...#"),
    "i": ("..#..", ".....", ".##..", "..#..", "..#..", "..#..", ".###."),
    "k": ("#....", "#....", "#..#.", "#.#..", "##...", "#.#..", "#..#."),
    "l": (".##..", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "m": (".....", ".....", "##.#.", "#.#.#", "#.#.#", "#...#", "#...#"),
    "n": (".....", ".....", "#.##.", "##..#", "#...#", "#...#", "#...#"),
    "o": (".....", ".....", ".###.", "#...#", "#...#", "#...#", ".###."),
    "p": (".....", ".....", "####.", "#...#", "####.", "#....", "#...."),
    "r": (".....", ".....", "#.##.", "##..#", "#....", "#....", "#...."),
    "s": (".....", ".....", ".###.", "#....", ".###.", "....#", "####."),
    "t": (".#...", ".#...", "###..", ".#...", ".#...", ".#..#", "..##."),
    "u": (".....", ".....", "#...#", "#...#", "#...#", "#..##", ".##.#"),
    "æ": (".....", ".....", "##.#.", "..#.#", ".####", "#.#..", ".#.##"),
}

_GLYPHS = list(FONT)
_BITMAPS = np.array(
    [[[c == "#" for c in row] for row in FONT[ch]] for ch in _GLYPHS], float
)  # glyph, row, column


class Status(StrEnum):
    """Outcome of reading an image."""

    OK = "ok"
    NOT_FOUND = "display_not_found"
    NOT_VISIBLE = "display_not_fully_visible"
    UNREADABLE = "text_not_readable"


@dataclass
class Reading:
    """The text read from the display, or why there is none."""

    status: Status
    grid: Quad | None = None
    # Match error of every glyph in every cell: shape (ROWS, COLS, glyphs).
    errors: np.ndarray | None = None

    def text(
        self, row: int, start: int = 0, end: int = COLS, alphabet: str | None = None
    ) -> str:
        """The text of a line, or part of it, with UNKNOWN for unclear cells.

        Restricting the alphabet to the characters a field can contain avoids
        confusing glyphs that differ by a few dots, like "1" and "l".
        """
        if self.errors is None:
            return ""
        idx = [i for i, ch in enumerate(_GLYPHS) if alphabet is None or ch in alphabet]
        text = []
        for errors in self.errors[row, start:end][:, idx]:
            first, second = np.argsort(errors)[:2]
            good = errors[first] <= MAX_ERROR and errors[second] - errors[first] >= MIN_MARGIN
            text.append(_GLYPHS[idx[first]] if good else UNKNOWN)
        return "".join(text)

    def match_errors(self, row: int, start: int, text: str) -> np.ndarray | None:
        """How well each cell from start matches the given text; None if the
        text has a character the font lacks or does not fit the line."""
        if self.errors is None or start + len(text) > COLS:
            return None
        if any(ch not in FONT for ch in text):
            return None
        cells = self.errors[row, start : start + len(text)]
        return cells[np.arange(len(text)), [_GLYPHS.index(ch) for ch in text]]

    @property
    def lines(self) -> list[str]:
        """All lines, read with the full font."""
        return [self.text(row) for row in range(ROWS)] if self.errors is not None else []


def homography(src, dst) -> np.ndarray:
    """Projective transform mapping the four src points to the dst points."""
    rows = []
    for (u, v), (x, y) in zip(src, dst, strict=True):
        rows.append([u, v, 1, 0, 0, 0, -u * x, -v * x, -x])
        rows.append([0, 0, 0, u, v, 1, -u * y, -v * y, -y])
    _, _, vt = np.linalg.svd(np.array(rows, float))
    return vt[-1].reshape(3, 3) / vt[-1][-1]


def project(h: np.ndarray, u, v):
    """Apply a projective transform to points."""
    w = h[2, 0] * u + h[2, 1] * v + h[2, 2]
    return (h[0, 0] * u + h[0, 1] * v + h[0, 2]) / w, (
        h[1, 0] * u + h[1, 1] * v + h[1, 2]
    ) / w


def sample(img: np.ndarray, x, y):
    """Bilinear interpolation of img at the points; clamped to the image."""
    x = np.clip(x, 0, img.shape[1] - 1.001)
    y = np.clip(y, 0, img.shape[0] - 1.001)
    x0 = x.astype(int)
    y0 = y.astype(int)
    fx = x - x0
    fy = y - y0
    return (
        img[y0, x0] * (1 - fx) * (1 - fy)
        + img[y0, x0 + 1] * fx * (1 - fy)
        + img[y0 + 1, x0] * (1 - fx) * fy
        + img[y0 + 1, x0 + 1] * fx * fy
    )


_UNIT: Quad = ((0, 0), (1, 0), (0, 1), (1, 1))
_GRID: Quad = ((0, 0), (COLS, 0), (0, ROWS), (COLS, ROWS))


# Finding the LCD window


def _otsu(values: np.ndarray) -> float:
    """Threshold that best splits the values in two groups."""
    if np.ptp(values) == 0:
        return float(values.flat[0])
    hist, edges = np.histogram(values, bins=128)
    centres = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * centres)
    with np.errstate(divide="ignore", invalid="ignore"):
        between = w0 * w1 * (m0 / w0 - (m0[-1] - m0) / w1) ** 2
    return float(centres[np.nanargmax(between)])


def _longest_runs(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Start and end (exclusive) of the longest run of True in every row."""
    padded = np.pad(mask.astype(np.int8), ((0, 0), (1, 1)))
    diff = np.diff(padded, axis=1)
    starts = np.zeros(mask.shape[0], int)
    ends = np.zeros(mask.shape[0], int)
    for i, row in enumerate(diff):
        s = np.flatnonzero(row == 1)
        e = np.flatnonzero(row == -1)
        if len(s):
            k = np.argmax(e - s)
            starts[i], ends[i] = s[k], e[k]
    return starts, ends


def _fit_edge(pos: np.ndarray, coord: np.ndarray) -> tuple[float, float]:
    """Robust line fit pos = a * coord + b."""
    keep = np.ones(len(pos), bool)
    a = b = 0.0
    for _ in range(3):
        a, b = np.polyfit(coord[keep], pos[keep], 1)
        resid = np.abs(pos - (a * coord + b))
        keep = resid <= max(2 * np.median(resid[keep]), 1.0)
    return a, b


def _intersect(vertical, horizontal) -> Point:
    """Intersection of x = a1*y + b1 and y = a2*x + b2."""
    a1, b1 = vertical
    a2, b2 = horizontal
    y = (a2 * b1 + b2) / (1 - a1 * a2)
    return a1 * y + b1, y


# Fractions of the first threshold also tried. In daylight the upper part
# of the window can be much less green than the lower part, and the first
# threshold then splits the window rather than separating it from the bezel.
LOWER_THRESHOLDS = (0.7, 0.5, 0.4)


def find_window(rgb: np.ndarray) -> tuple[Status, Quad | None]:
    """Find the LCD window's corners in the image."""
    status, windows = find_windows(rgb)
    return status, windows[0] if windows else None


def find_windows(rgb: np.ndarray) -> tuple[Status, list[Quad]]:
    """Find candidates for the LCD window's corners in the image, the most
    likely first: the one whose grid reads best is to be used. The status
    is that of the first threshold tried, when no candidate is found."""
    height, width = rgb.shape[:2]
    scale = SEARCH_WIDTH / width
    small = np.asarray(
        Image.fromarray(rgb).resize((SEARCH_WIDTH, round(height * scale))), float
    )
    r, g, b = small[..., 0], small[..., 1], small[..., 2]
    green = g - (r + b) / 2
    otsu = _otsu(green)
    threshold = max(otsu, 4.0)
    status, quad = _find_window(green > threshold, scale)
    windows = [quad] if status is Status.OK else []
    if status is Status.OK:
        for fraction in LOWER_THRESHOLDS:
            lower = otsu * fraction
            if lower < 4.0:
                break
            found, quad = _find_window(green > lower, scale)
            if found is Status.OK:
                windows.append(quad)
    else:
        # In daylight the grey bezel turns slightly green and the first
        # threshold only separates it from the red housing; split the
        # greener part again.
        upper = green[green > threshold]
        if upper.size:
            found, quad = _find_window(green > max(_otsu(upper), 4.0), scale)
            if found is Status.OK:
                windows.append(quad)
    return (Status.OK if windows else status), windows


def _find_window(mask: np.ndarray, scale: float) -> tuple[Status, Quad | None]:
    """Find the window's corners in a mask of its pixels."""
    # Close the gaps the text leaves, then remove specks.
    img = Image.fromarray(mask.astype(np.uint8) * 255)
    img = img.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    img = img.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    mask = np.asarray(img) > 0

    starts, ends = _longest_runs(mask)
    lengths = ends - starts
    if lengths.max() < MIN_WINDOW_WIDTH * SEARCH_WIDTH:
        return Status.NOT_FOUND, None
    rows = np.flatnonzero(lengths > 0.6 * lengths.max())
    top, bottom = rows.min(), rows.max()
    tops, bottoms = _longest_runs(mask.T)
    cols = np.flatnonzero(
        (bottoms - tops > 0.6 * (bottom - top))
        & (tops <= top + 0.5 * (bottom - top))
    )
    if len(rows) < 10 or len(cols) < 10:
        return Status.NOT_FOUND, None
    if (
        starts[rows].min() < EDGE_MARGIN
        or ends[rows].max() > mask.shape[1] - EDGE_MARGIN
        or tops[cols].min() < EDGE_MARGIN
        or bottoms[cols].max() > mask.shape[0] - EDGE_MARGIN
    ):
        return Status.NOT_VISIBLE, None

    # Fit the edges away from the rounded corners.
    def middle(idx):
        n = len(idx)
        return idx[n // 6 : n - n // 6]

    r_mid = middle(rows)
    c_mid = middle(cols)
    left = _fit_edge(starts[r_mid].astype(float), r_mid.astype(float))
    right = _fit_edge(ends[r_mid].astype(float), r_mid.astype(float))
    upper = _fit_edge(tops[c_mid].astype(float), c_mid.astype(float))
    lower = _fit_edge(bottoms[c_mid].astype(float), c_mid.astype(float))
    corners = [
        _intersect(left, upper),
        _intersect(right, upper),
        _intersect(left, lower),
        _intersect(right, lower),
    ]
    quad = tuple((x / scale, y / scale) for x, y in corners)
    return Status.OK, quad  # type: ignore[return-value]


# Locating the character grid

_COL = np.arange(COLS)
_ROW = np.arange(ROWS)


def _glyph_points(du: float = 0.0, dv: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Grid coordinates of every glyph dot: arrays of shape (ROWS, COLS, GLYPH_H, GLYPH_W)."""
    r, c, j, i = np.meshgrid(
        _ROW, _COL, np.arange(GLYPH_H), np.arange(GLYPH_W), indexing="ij"
    )
    return c + (i + 0.5 + du) / CELL_W, r + (j + 0.5 + dv) / CELL_H


def _gap_points() -> tuple[np.ndarray, np.ndarray]:
    """Grid coordinates along the blank dot column and rows of every cell."""
    k = np.linspace(0, 1, 9)[:-1]
    r, c, t = np.meshgrid(_ROW, _COL, k, indexing="ij")
    gap_u = c + (CELL_W - 0.5) / CELL_W
    gap_v = r + (GLYPH_H + (CELL_H - GLYPH_H) / 2) / CELL_H
    u = np.concatenate([np.broadcast_to(gap_u, t.shape).ravel(), (c + t).ravel()])
    v = np.concatenate([(r + t).ravel(), np.broadcast_to(gap_v, t.shape).ravel()])
    return u, v


_INK_U, _INK_V = (a.ravel() for a in _glyph_points())
_GAP_U, _GAP_V = _gap_points()


def _intensity(image: Image.Image) -> np.ndarray:
    """How bright each pixel is, as the dots differ from the background in.

    Half brightness, half greenness: sunlight, haze and dust on the glass add
    white light, which brightens the dots too but leaves their greenness,
    while the LCD background is green and the dots are not.
    """
    rgb = np.asarray(image.convert("RGB"), float)
    green = np.clip((rgb[..., 1] - (rgb[..., 0] + rgb[..., 2]) / 2) * 3, 0, 255)
    return (green + np.asarray(image.convert("L"), float)) / 2


def _darkness(gray: np.ndarray, dot: float) -> np.ndarray:
    """How much darker than the local background each pixel is, in percent."""
    img = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8))
    # Remove specks of lit dust, which are much smaller than a dot.
    img = img.filter(ImageFilter.MedianFilter(max(3, int(dot / 3) | 1)))
    # The background is the brightest in each neighbourhood, so that the
    # dark dots do not darken it. Found on blocks of a third of a dot, as
    # a max filter of the full image is slow.
    arr = np.asarray(img)
    f = max(1, int(dot / 3))
    h, w = arr.shape[0] // f * f, arr.shape[1] // f * f
    blocks = arr[:h, :w].reshape(h // f, f, w // f, f).max(axis=(1, 3))
    background = np.asarray(
        Image.fromarray(blocks)
        .filter(ImageFilter.MaxFilter(int(1.5 * dot / f) | 1))
        .filter(ImageFilter.GaussianBlur(1.5 * dot / f))
        .resize((w, h), Image.Resampling.BILINEAR),
        float,
    )
    background = np.pad(
        background, ((0, arr.shape[0] - h), (0, arr.shape[1] - w)), mode="edge"
    )
    smooth = np.asarray(img.filter(ImageFilter.BoxBlur(max(1, round(dot / 5)))), float)
    return (background - smooth) / np.maximum(background, 1) * 100


def _fit_grid(
    dark: np.ndarray, corners: np.ndarray, dot: float, steps: tuple[float, ...]
) -> np.ndarray:
    """Move the grid corners so that the glyph dots are dark and the gaps light.

    steps are the moves tried, in dots, from coarse to fine.
    """

    def score(c):
        h = homography(_GRID, c)
        ink = sample(dark, *project(h, _INK_U, _INK_V)).mean()
        gap = sample(dark, *project(h, _GAP_U, _GAP_V)).mean()
        return ink - gap

    moves = []
    for i in range(4):
        for j in range(2):
            m = np.zeros((4, 2))
            m[i, j] = 1
            moves.extend([m, -m])
    moves.extend(np.tile(m, (4, 1)) for m in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    # Take the best move each round: taking the first that helps can lock
    # the grid a few dots off when it starts far from the text.
    best = score(corners)
    for step in steps:
        for _ in range(20):
            start = corners
            for m in moves:
                candidate = start + m * step * dot
                if (s := score(candidate)) > best:
                    best, corners = s, candidate
            if corners is start:
                break
    return corners


# Reading the characters

SEGMENTS = ((0, COLS // 2), (COLS // 2, COLS))
_OFFSETS = np.round(np.arange(-0.5, 0.51, 0.1), 2)


def _segment_dots(
    dark: np.ndarray, h: np.ndarray, row: int, cols: tuple[int, int], du, dv
) -> np.ndarray:
    """Dot values of a segment of a line, shifted by (du, dv) dots."""
    u, v = _glyph_points(du, dv)
    return sample(
        dark, *project(h, u[row, cols[0] : cols[1]], v[row, cols[0] : cols[1]])
    )


def _glyph_errors(z: np.ndarray) -> np.ndarray:
    """Mean squared error of every cell against every glyph: shape (cells, glyphs).

    Each glyph is scaled to fit the cell, within limits, so that a cell in a
    faint part of the display still matches.
    """
    flat = z.reshape(len(z), 1, -1)
    glyphs = _BITMAPS.reshape(1, len(_GLYPHS), -1)
    ink = np.maximum(glyphs.sum(axis=2), 1)
    scale = np.clip((flat * glyphs).sum(axis=2) / ink, MIN_SCALE, MAX_SCALE)
    return ((flat - scale[..., None] * glyphs) ** 2).mean(axis=2)


def _read_segment(
    dark: np.ndarray, h: np.ndarray, row: int, cols: tuple[int, int]
) -> np.ndarray:
    """Match the cells of a segment of a line against the font.

    The sharpest sub-dot offset aligns the samples with the dots, but cannot
    tell whether they are a whole dot off; the font can.
    """
    best_score = -1.0
    du = dv = 0.0
    for u in _OFFSETS:
        for v in _OFFSETS:
            dots = _segment_dots(dark, h, row, cols, u, v)
            score = np.abs(dots - np.median(dots)).mean()
            if score > best_score:
                best_score, du, dv = score, u, v
    dots = _segment_dots(dark, h, row, cols, du, dv)
    background = np.median(dots)
    peak = np.percentile(dots, 99) - background
    lit = dots[dots > background + max(MIN_CONTRAST, peak / 2)]
    if len(lit) == 0 or lit.mean() - background < MIN_CONTRAST * 1.5:
        # Blank: perfect for a space, impossible for anything else.
        errors = np.ones((cols[1] - cols[0], len(_GLYPHS)))
        errors[:, _GLYPHS.index(" ")] = 0
        return errors
    contrast = lit.mean() - background
    best: np.ndarray | None = None
    for i in (-1, 0, 1):
        for j in (-1, 0, 1):
            dots = _segment_dots(dark, h, row, cols, du + i, dv + j)
            errors = _glyph_errors((dots - background) / contrast)
            if best is None or errors.min(axis=1).sum() < best.min(axis=1).sum():
                best = errors
    return best


def _read_at(
    image: Image.Image, corners: np.ndarray, steps: tuple[float, ...] = FINE_STEPS
) -> Reading:
    """Fit the grid near corners and read the text."""
    dot = float(np.hypot(*(corners[1] - corners[0]))) / (COLS * CELL_W)

    # Work on the grid's surroundings only.
    margin = 4 * dot
    width, height = image.size
    x0 = max(int(corners[:, 0].min() - margin), 0)
    y0 = max(int(corners[:, 1].min() - margin), 0)
    x1 = min(int(corners[:, 0].max() + margin), width)
    y1 = min(int(corners[:, 1].max() + margin), height)
    if x1 - x0 < COLS * CELL_W or y1 - y0 < ROWS * CELL_H:
        return Reading(Status.NOT_VISIBLE)
    gray = _intensity(image.crop((x0, y0, x1, y1)))
    dark = _darkness(gray, dot)
    corners = _fit_grid(dark, corners - (x0, y0), dot, steps)
    h = homography(_GRID, corners)

    errors = np.array(
        [
            np.concatenate([_read_segment(dark, h, row, cols) for cols in SEGMENTS])
            for row in range(ROWS)
        ]
    )
    grid = tuple((float(x) + x0, float(y) + y0) for x, y in corners)
    return Reading(Status.OK, grid, errors)  # type: ignore[arg-type]


def _score(reading: Reading) -> tuple[float, float]:
    """How well the cells match the font, lower is better: the fraction of
    unclear cells, then the mean error."""
    assert reading.errors is not None
    text = "".join(reading.lines)
    return text.count(UNKNOWN) / len(text), float(reading.errors.min(axis=2).mean())


def read_display(image: Image.Image, hint: Quad | None = None) -> Reading:
    """Read the display's text from a camera image.

    hint is the grid from an earlier reading. The camera rarely moves, so it
    is tried as well as the grid found from the window, and the one that
    matches the font best is used. It also covers for the window not being
    found, as long as it reads well.
    """
    status, windows = find_windows(np.asarray(image.convert("RGB")))
    readings = []

    def read_window(window: Quad) -> None:
        to_image = homography(_UNIT, window)
        corners = np.array([project(to_image, u, v) for u, v in GRID_IN_WINDOW])
        # Coarse steps reach further, but can also wander off.
        for steps in ((2, *FINE_STEPS), FINE_STEPS):
            reading = _read_at(image, corners, steps)
            if reading.errors is not None:
                readings.append(reading)

    if windows:
        read_window(windows[0])
    if hint is not None:
        reading = _read_at(image, np.array(hint, float))
        if reading.errors is not None and (
            windows or _score(reading)[0] <= MAX_HINT_UNCLEAR
        ):
            readings.append(reading)
    for window in windows[1:]:
        if readings and min(_score(r)[0] for r in readings) <= GOOD_UNCLEAR:
            break
        read_window(window)
    if not readings:
        return Reading(status if status is not Status.OK else Status.NOT_VISIBLE)
    return min(readings, key=_score)
