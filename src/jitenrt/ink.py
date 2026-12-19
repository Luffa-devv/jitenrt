"""Measure where the glyphs in a detection box actually are, for the overlay's
highlight and hit test only; nothing here changes what is read.
See docs/internals.md, "Hover geometry"."""

from __future__ import annotations

from typing import Iterable, Sequence

from .models import TextRegion


# Rows with less than this share of the busiest row's ink are noise.
_ROW_THRESHOLD = 0.12
# Plausible ink height as a share of the line's glyph pitch.
_PLAUSIBLE_LINE = (0.4, 3.0)
# Vertical overlap, as a share of the shorter box, that puts two boxes on one line.
_SAME_LINE_OVERLAP = 0.5
# Ink this many times longer than thick may be a drawn rule rather than 一.
_RULE_ASPECT = 8.0
# A brush stroke's terminal is this much thicker than its shaft; a rule is uniform.
_TERMINAL_RATIO = 2.5
# Share of the shorter box inside the longer one that makes its text a duplicate.
_REDUNDANT_OVERLAP = 0.6
# The narrowest and widest a character may measure, as a share of the nominal width.
_NARROWEST = 0.35
_WIDEST = 2.2
# Cost of a cell of the wrong width against the ink a cut falls on.
_WIDTH_WEIGHT = 5.0
# How far, in characters, a boundary may sit from even spacing.
_DRIFT = 3.0
# Marks per dot character, checked against the dots found in the ink.
_DOT_COUNTS = {"…": 3, "‥": 2, "・": 1, "．": 1, ".": 1}
# A dot's largest size, as a share of a character's width and of the line's height.
_DOT_WIDTH = 0.35
_DOT_HEIGHT = 0.35


def _numpy():
    try:
        import numpy
    except Exception:  # pragma: no cover - numpy ships with the OCR stack
        return None
    return numpy


def ink_rows(crop) -> tuple[int, int] | None:
    """The first and last row of `crop` carrying text, or None; polarity from the border."""

    numpy = _numpy()
    if numpy is None:
        return None
    pixels = numpy.asarray(crop.convert("L"), dtype=numpy.int16)
    if pixels.size == 0 or pixels.shape[0] < 3:
        return None
    border = numpy.concatenate(
        (pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1])
    )
    background = float(numpy.median(border))
    distance = numpy.abs(pixels - background)
    # A fraction of the strongest contrast: steadier than Otsu on gradients.
    strongest = float(distance.max())
    if strongest < 24.0:
        return None
    counts = (distance > strongest * 0.45).sum(axis=1)
    peak = float(counts.max())
    if peak <= 0:
        return None
    rows = numpy.nonzero(counts >= peak * _ROW_THRESHOLD)[0]
    if rows.size == 0:
        return None
    return int(rows[0]), int(rows[-1])


def _measured_rows(image, region: TextRegion):
    """The region's ink bounds, or None to keep its detection box."""

    left, top, right, bottom = region.bounds
    box = (
        max(0, int(left)),
        max(0, int(top)),
        min(image.width, int(right) + 1),
        min(image.height, int(bottom) + 1),
    )
    if box[2] <= box[0] or box[3] <= box[1] or region.vertical:
        # Vertical text would need columns measured; not done.
        return None
    try:
        measured = ink_rows(image.crop(box))
    except Exception:
        return None
    if measured is None:
        return None
    first, last = measured
    if bottom - top <= 0:
        return None
    # Japanese glyphs are square, so the pitch says whether this is text.
    pitch = (right - left) / len(region.text) if region.text else 0.0
    if pitch > 0:
        lowest, highest = _PLAUSIBLE_LINE
        if not lowest <= (last - first + 1) / pitch <= highest:
            return None
    return (left, box[1] + first, right, box[1] + last)


def _measured_edges(image, region: TextRegion, bounds):
    """The region's character boundaries, or None to divide the box evenly."""

    if len(region.text) < 2:
        return None
    left, top, right, bottom = bounds or region.bounds
    box = (
        max(0, int(left)),
        max(0, int(top)),
        min(image.width, int(right) + 1),
        min(image.height, int(bottom) + 1),
    )
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    try:
        mask = reading_mask(image.crop(box), region.vertical)
        edges = measure_edges(mask, region.text)
    except Exception:
        return None
    if edges is None:
        return None
    # Rebase from the whole-pixel crop onto the bounds the overlay draws from.
    start = (top if region.vertical else left) - (box[1] if region.vertical else box[0])
    return tuple(edge - start for edge in edges)


def tighten(image, regions: Iterable[TextRegion]) -> tuple[TextRegion, ...]:
    """Attach measured ink bounds and character boundaries to each region that
    can be measured plausibly."""

    tightened: list[TextRegion] = []
    for region in regions:
        bounds = _measured_rows(image, region)
        edges = _measured_edges(image, region, bounds)
        if bounds is None and edges is None:
            tightened.append(region)
            continue
        tightened.append(
            TextRegion(
                polygon=region.polygon,
                text=region.text,
                confidence=region.confidence,
                vertical=region.vertical,
                ink_bounds=bounds if bounds is not None else region.ink_bounds,
                character_edges=edges,
                character_alternatives=region.character_alternatives,
            )
        )
    return tuple(tightened)


def reading_mask(crop, vertical: bool):
    """Ink of `crop` with the reading direction along axis 1 (vertical text transposed)."""

    numpy = _numpy()
    if numpy is None:
        return None
    pixels = numpy.asarray(crop.convert("L"), dtype=numpy.int16)
    if pixels.size == 0:
        return None
    mask = _ink_mask(pixels)
    if mask is None:
        return None
    return mask.T if vertical else mask


def _marks(mask):
    """Each run of columns carrying ink, with its width and vertical extent."""

    numpy = _numpy()
    columns = mask.sum(axis=0)
    found = []
    start = None
    for position, filled in enumerate(columns > 0):
        if filled and start is None:
            start = position
        elif not filled and start is not None:
            found.append((start, position - 1))
            start = None
    if start is not None:
        found.append((start, len(columns) - 1))
    described = []
    for first, last in found:
        rows = numpy.nonzero(mask[:, first : last + 1].sum(axis=1))[0]
        if rows.size == 0:
            continue
        described.append(
            (first, last, last - first + 1, int(rows[-1] - rows[0] + 1))
        )
    return described


def _dot_runs(mask, step: float):
    """Runs of three or more dot-sized marks with no other glyph between them."""

    height = mask.shape[0]
    runs = []
    current: list = []
    for mark in _marks(mask):
        dot = (
            mark[2] <= step * _DOT_WIDTH
            and mark[3] <= height * _DOT_HEIGHT
            # Round, not a sliver: a dash is thin and wide, a tick thin and tall.
            and 0.5 <= mark[3] / max(1, mark[2]) <= 2.0
        )
        if dot:
            current.append(mark)
            continue
        if len(current) >= 3:
            runs.append(current)
        current = []
    if len(current) >= 3:
        runs.append(current)
    return runs


def _dot_pins(mask, text: str, step: float):
    """Boundaries fixed by dot runs, as (character index, column) pairs; none
    unless the ink's runs match the text's dot characters exactly."""

    runs = _dot_runs(mask, step)
    if not runs:
        return ()
    spans = []
    index = 0
    while index < len(text):
        if text[index] in _DOT_COUNTS:
            start = index
            while index < len(text) and text[index] in _DOT_COUNTS:
                index += 1
            spans.append((start, index))
        else:
            index += 1
    if len(spans) != len(runs):
        return ()
    pins: list[tuple[int, float]] = []
    for (start, end), run in zip(spans, runs):
        if sum(_DOT_COUNTS[character] for character in text[start:end]) != len(run):
            return ()
        # The run reaches half the dot spacing past its outermost dots.
        centres = [(mark[0] + mark[1]) / 2 for mark in run]
        pitch = (centres[-1] - centres[0]) / (len(centres) - 1)
        before = centres[0] - pitch / 2
        after = centres[-1] + pitch / 2
        width = (after - before) / (end - start)
        for offset in range(end - start + 1):
            pins.append((start + offset, before + width * offset))
    return tuple(pins)


def _segment_edges(coverage, count: int):
    """Cuts for `count` characters over one stretch of a line: the best whole set
    by dynamic programming, scoring ink under each cut and each cell's width."""

    numpy = _numpy()
    if numpy is None or coverage is None:
        return None
    extent = int(len(coverage))
    if count < 2 or extent < count * 2:
        return None
    peak = float(coverage.max())
    if peak <= 0:
        return None
    # 0 in a clean gap, 1 in the thickest ink; padded so the far edge scores too.
    cost = numpy.concatenate((coverage / peak, [0.0]))
    step = extent / count
    lowest = max(1, int(step * _NARROWEST))
    highest = min(extent, max(lowest + 1, int(round(step * _WIDEST))))
    if highest <= lowest:
        return None
    widths = numpy.arange(lowest, highest + 1)
    penalty = _WIDTH_WEIGHT * ((widths - step) / step) ** 2
    infinity = float("inf")

    scores = numpy.full((count + 1, extent + 1), infinity)
    previous = numpy.zeros((count + 1, extent + 1), dtype=numpy.int32)
    scores[0, 0] = 0.0
    for cut in range(1, count + 1):
        reachable = numpy.full((len(widths), extent + 1), infinity)
        for index, width in enumerate(widths):
            reachable[index, width:] = scores[cut - 1, : extent + 1 - width] + penalty[index]
        chosen = numpy.argmin(reachable, axis=0)
        row = reachable[chosen, numpy.arange(extent + 1)]
        if cut < count:
            row = row + cost
            # Keep each cut within _DRIFT characters of even spacing.
            first = max(0, int(cut * step - _DRIFT * step))
            last = min(extent, int(cut * step + _DRIFT * step))
            row[:first] = infinity
            row[last + 1 :] = infinity
        else:
            # The last cell has to end at the end of the line.
            row[:extent] = infinity
        scores[cut] = row
        previous[cut] = numpy.arange(extent + 1) - widths[chosen]

    if not numpy.isfinite(scores[count, extent]):
        return None
    edges = [extent]
    position = extent
    for cut in range(count, 0, -1):
        position = int(previous[cut, position])
        if position < 0:
            return None
        edges.append(position)
    edges.reverse()
    return tuple(float(edge) for edge in edges)


def measure_edges(mask, text: str):
    """Offsets where each character of `text` begins and ends along its line
    (len(text) + 1), or None to divide evenly. Dot runs are pinned first."""

    numpy = _numpy()
    if numpy is None or mask is None:
        return None
    count = len(text)
    extent = int(mask.shape[1])
    if count < 2 or extent < count * 2:
        return None
    coverage = mask.sum(axis=0).astype(float)
    step = extent / count
    pins = _dot_pins(mask, text, step)

    fixed = {0: 0.0, count: float(extent)}
    for index, position in pins:
        # The line's own ends always win.
        if 0 < index < count:
            fixed[index] = position
    marks = sorted(fixed)

    edges: list[float] = [fixed[0]]
    for first, last in zip(marks, marks[1:]):
        start, stop = fixed[first], fixed[last]
        span = last - first
        if span == 1:
            edges.append(stop)
            continue
        low, high = int(round(start)), int(round(stop))
        measured = (
            _segment_edges(coverage[low:high], span) if high - low >= span * 2 else None
        )
        if measured is None:
            # Even spacing, still anchored at both ends of the stretch.
            width = (stop - start) / span
            edges.extend(start + width * offset for offset in range(1, span + 1))
            continue
        edges.extend(low + value for value in measured[1:-1])
        edges.append(stop)
    if len(edges) != count + 1:
        return None
    return tuple(edges)


def _overlap(a_low: float, a_high: float, b_low: float, b_high: float) -> float:
    return max(0.0, min(a_high, b_high) - max(a_low, b_low))


def drop_redundant(regions: Sequence[TextRegion]) -> tuple[TextRegion, ...]:
    """Remove a region lying on a longer one that already contains all its text."""

    keep: list[TextRegion] = []
    for index, region in enumerate(regions):
        left, top, right, bottom = region.text_bounds
        redundant = False
        for other_index, other in enumerate(regions):
            if other_index == index or not other.text:
                continue
            if region.text not in other.text or len(region.text) >= len(other.text):
                continue
            other_left, other_top, other_right, other_bottom = other.text_bounds
            height = min(bottom - top, other_bottom - other_top)
            width = right - left
            if height <= 0 or width <= 0:
                continue
            vertical = _overlap(top, bottom, other_top, other_bottom)
            horizontal = _overlap(left, right, other_left, other_right)
            if (
                vertical >= height * _SAME_LINE_OVERLAP
                and horizontal >= width * _REDUNDANT_OVERLAP
            ):
                redundant = True
                break
        if not redundant:
            keep.append(region)
    return tuple(keep)


def _ink_mask(pixels):
    """Boolean mask of pixels that stand out from the crop's background."""

    numpy = _numpy()
    if numpy is None or pixels.size == 0:
        return None
    border = numpy.concatenate((pixels[0], pixels[-1]))
    background = float(numpy.median(border))
    distance = numpy.abs(pixels - background)
    strongest = float(distance.max())
    if strongest < 24.0:
        return None
    return distance > strongest * 0.45


def _rule_like(mask, first: int, last: int) -> bool:
    """Whether long, thin ink in columns `first`..`last` is a drawn rule: uniform
    thickness, where a written 一 ends in a heavier terminal."""

    numpy = _numpy()
    if numpy is None or last < first:
        return False
    strip = mask[:, first : last + 1]
    if strip.size == 0:
        return False
    rows = numpy.nonzero(strip.sum(axis=1))[0]
    columns = strip.sum(axis=0)
    filled = numpy.nonzero(columns)[0]
    if rows.size == 0 or filled.size == 0:
        return False
    band_height = float(rows[-1] - rows[0] + 1)
    width = float(filled[-1] - filled[0] + 1)
    if band_height <= 0 or width / band_height < _RULE_ASPECT:
        return False
    # Filled columns only, so a gap inside a dash doesn't drag the median down.
    shaft = float(numpy.median(columns[filled]))
    peak = float(columns.max())
    return peak < shaft * _TERMINAL_RATIO


def extend_to_ink(image, box, *, gap: int = 6, limit: float = 1.2, density: float = 0.25):
    """Widen a detection box over free-standing stroke-like ink past its edges
    (a dropped 一), unless that ink is a drawn rule."""

    numpy = _numpy()
    if numpy is None:
        return box
    left, top, right, bottom = (int(round(value)) for value in box)
    if right <= left or bottom <= top:
        return box
    reach = int(max(1.0, (bottom - top) * limit))
    window_left = max(0, left - reach)
    window_right = min(image.width, right + reach)
    band = image.crop((window_left, max(0, top), window_right, min(image.height, bottom)))
    pixels = numpy.asarray(band.convert("L"), dtype=numpy.int16)
    mask = _ink_mask(pixels)
    if mask is None:
        return box
    coverage = mask.sum(axis=0)
    band_height = max(1, mask.shape[0])
    ceiling = band_height * density

    def walk(start: int, step: int) -> tuple[int, bool]:
        """The furthest stroke-like column, and whether a gap ended the walk
        (a free-standing mark) rather than a solid column (another glyph)."""

        edge = start
        empty = 0
        position = start
        while 0 <= position + step < len(coverage):
            position += step
            filled = coverage[position]
            if filled > ceiling:
                return edge, False
            if filled:
                edge = position
                empty = 0
            else:
                empty += 1
                if empty >= gap:
                    return edge, True
        return edge, True

    inner_left = left - window_left
    inner_right = right - window_left - 1
    reached_left, clean_left = walk(inner_left, -1)
    reached_right, clean_right = walk(inner_right, 1)
    if clean_left and _rule_like(mask, reached_left, inner_left - 1):
        clean_left = False
    if clean_right and _rule_like(mask, inner_right + 1, reached_right):
        clean_right = False
    new_left = window_left + reached_left if clean_left else left
    new_right = (window_left + reached_right + 1) if clean_right else right
    return (min(left, new_left), top, max(right, new_right), bottom)


def drop_clipped(image, regions: Sequence[TextRegion]) -> tuple[TextRegion, ...]:
    """Remove lines cut in half by the capture's edge: touching it and markedly
    shorter than the median line."""

    if len(regions) < 2:
        return tuple(regions)
    heights = sorted(
        region.text_bounds[3] - region.text_bounds[1] for region in regions
    )
    median = heights[len(heights) // 2]
    if median <= 0:
        return tuple(regions)
    keep = []
    for region in regions:
        left, top, right, bottom = region.text_bounds
        touches = top <= 1 or bottom >= image.height - 2
        if touches and (bottom - top) < median * 0.65:
            continue
        keep.append(region)
    return tuple(keep) if keep else tuple(regions)


__all__ = [
    "drop_clipped",
    "drop_redundant",
    "extend_to_ink",
    "ink_rows",
    "tighten",
]
