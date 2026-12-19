from __future__ import annotations

import math
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import blake2b
from pathlib import Path
from typing import Callable, Protocol, Sequence

import numpy as np
from PIL import Image

from .config import Config
from .language import CHINESE, JAPANESE, selected_language
from .models import Point, TextRegion


class OcrBackend(Protocol):
    name: str

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]: ...


class OcrUnavailable(RuntimeError):
    pass


def _box_dimensions(box: np.ndarray) -> tuple[float, float]:
    width = max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3]))
    height = max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2]))
    return float(width), float(height)


def _tile_origins(length: int, tile_size: int, overlap: int) -> tuple[int, ...]:
    """Return native-resolution tile origins without resizing the source image."""
    if length <= tile_size:
        return (0,)
    stride = max(1, tile_size - overlap)
    return tuple(range(0, length, stride))


def _box_bounds(box: np.ndarray) -> tuple[float, float, float, float]:
    return (
        float(np.min(box[:, 0])),
        float(np.min(box[:, 1])),
        float(np.max(box[:, 0])),
        float(np.max(box[:, 1])),
    )


def _box_overlap(first: np.ndarray, second: np.ndarray) -> tuple[float, float]:
    """Return intersection-over-union and intersection-over-smaller-area."""
    a_left, a_top, a_right, a_bottom = _box_bounds(first)
    b_left, b_top, b_right, b_bottom = _box_bounds(second)
    width = max(0.0, min(a_right, b_right) - max(a_left, b_left))
    height = max(0.0, min(a_bottom, b_bottom) - max(a_top, b_top))
    intersection = width * height
    a_area = max(0.0, a_right - a_left) * max(0.0, a_bottom - a_top)
    b_area = max(0.0, b_right - b_left) * max(0.0, b_bottom - b_top)
    union = a_area + b_area - intersection
    return (
        intersection / union if union else 0.0,
        intersection / min(a_area, b_area) if min(a_area, b_area) else 0.0,
    )


def _deduplicate_boxes(boxes: list[np.ndarray]) -> list[np.ndarray]:
    """Remove duplicate detections produced in overlapping tiles."""
    ordered = sorted(
        boxes,
        key=lambda box: (_box_dimensions(box)[0] * _box_dimensions(box)[1]),
        reverse=True,
    )
    kept: list[np.ndarray] = []
    for box in ordered:
        if any(
            iou >= 0.55 or contained >= 0.88
            for existing in kept
            for iou, contained in (_box_overlap(box, existing),)
        ):
            continue
        kept.append(box)
    return kept


@dataclass(frozen=True)
class _TileDetection:
    """A detector polygon together with the source tile that produced it."""

    box: np.ndarray
    tile: tuple[int, int, int, int]


def _axis_aligned_box(
    left: float, top: float, right: float, bottom: float
) -> np.ndarray:
    return np.asarray(
        [[left, top], [right, top], [right, bottom], [left, bottom]],
        dtype=np.float32,
    )


def _touches_tile_edge(detection: _TileDetection, edge: str) -> bool:
    left, top, right, bottom = _box_bounds(detection.box)
    tile_left, tile_top, tile_right, tile_bottom = detection.tile
    width, height = _box_dimensions(detection.box)
    margin = max(3.0, min(12.0, min(width, height) * 0.30))
    return {
        "left": left <= tile_left + margin,
        "top": top <= tile_top + margin,
        "right": right >= tile_right - margin,
        "bottom": bottom >= tile_bottom - margin,
    }[edge]


def _detections_share_tile_seam(
    first: _TileDetection, second: _TileDetection
) -> bool:
    """Return whether two aligned detections are complementary tile fragments."""

    if first.tile == second.tile:
        return False
    a_left, a_top, a_right, a_bottom = _box_bounds(first.box)
    b_left, b_top, b_right, b_bottom = _box_bounds(second.box)
    a_width, a_height = a_right - a_left, a_bottom - a_top
    b_width, b_height = b_right - b_left, b_bottom - b_top
    if min(a_width, a_height, b_width, b_height) <= 0:
        return False
    first_vertical = a_height > a_width * 1.35
    second_vertical = b_height > b_width * 1.35
    if first_vertical != second_vertical:
        return False

    # A fragment may stop short of the seam where the tile edge cut a glyph;
    # fragments already overlapping in the shared strip need only one edge touch.
    earlier, later = (
        (first, second) if first.tile[:2] <= second.tile[:2] else (second, first)
    )

    if first_vertical:
        if first.tile[0] != second.tile[0]:
            return False
        vertical_overlap = max(0.0, min(a_bottom, b_bottom) - max(a_top, b_top))
        complementary_edges = (
            _touches_tile_edge(first, "bottom")
            and _touches_tile_edge(second, "top")
        ) or (
            _touches_tile_edge(second, "bottom")
            and _touches_tile_edge(first, "top")
        ) or (
            vertical_overlap > 0
            and (
                _touches_tile_edge(earlier, "bottom")
                or _touches_tile_edge(later, "top")
            )
        )
        horizontal_overlap = max(0.0, min(a_right, b_right) - max(a_left, b_left))
        return (
            complementary_edges
            and min(a_width, b_width) / max(a_width, b_width) >= 0.55
            and horizontal_overlap / min(a_width, b_width) >= 0.65
        )

    if first.tile[1] != second.tile[1]:
        return False
    horizontal_overlap = max(0.0, min(a_right, b_right) - max(a_left, b_left))
    complementary_edges = (
        _touches_tile_edge(first, "right")
        and _touches_tile_edge(second, "left")
    ) or (
        _touches_tile_edge(second, "right")
        and _touches_tile_edge(first, "left")
    ) or (
        horizontal_overlap > 0
        and (
            _touches_tile_edge(earlier, "right")
            or _touches_tile_edge(later, "left")
        )
    )
    vertical_overlap = max(0.0, min(a_bottom, b_bottom) - max(a_top, b_top))
    return (
        complementary_edges
        and min(a_height, b_height) / max(a_height, b_height) >= 0.55
        and vertical_overlap / min(a_height, b_height) >= 0.65
    )


def _reconstruct_tile_seams(
    detections: list[_TileDetection],
) -> list[np.ndarray]:
    """Union partial text boxes split by overlapping detector tiles."""

    if len(detections) < 2:
        return _deduplicate_boxes([detection.box for detection in detections])
    parents = list(range(len(detections)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(first: int, second: int) -> None:
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    for first_index, first in enumerate(detections):
        for second_index in range(first_index + 1, len(detections)):
            if _detections_share_tile_seam(first, detections[second_index]):
                union(first_index, second_index)

    groups: dict[int, list[np.ndarray]] = {}
    for index, detection in enumerate(detections):
        groups.setdefault(find(index), []).append(detection.box)

    reconstructed: list[np.ndarray] = []
    for boxes in groups.values():
        if len(boxes) == 1:
            reconstructed.append(boxes[0])
            continue
        bounds = [_box_bounds(box) for box in boxes]
        reconstructed.append(
            _axis_aligned_box(
                min(bound[0] for bound in bounds),
                min(bound[1] for bound in bounds),
                max(bound[2] for bound in bounds),
                max(bound[3] for bound in bounds),
            )
        )
    return _deduplicate_boxes(reconstructed)


def tile_settings(config: Config) -> tuple[int, int]:
    """Detection tile size and overlap, clamped as the detector uses them."""

    size = max(320, min(960, int(config.get("ocr.tile_size", 960))))
    overlap = max(32, int(config.get("ocr.tile_overlap", 96)))
    return size, overlap


def _region_spans(
    length: int, tile_size: int, overlap: int, low: float, high: float
) -> list[tuple[int, int]]:
    """The full frame's tile spans along one axis that [low, high) reaches
    beyond the neighbouring tiles' overlap."""

    spans = [(origin, min(length, origin + tile_size)) for origin in _tile_origins(length, tile_size, overlap)]
    needed = []
    for index, (start, end) in enumerate(spans):
        if not (start < high and end > low):
            continue
        own_start = spans[index - 1][1] if index > 0 else start
        own_end = spans[index + 1][0] if index + 1 < len(spans) else end
        if own_start < high and own_end > low:
            needed.append((start, end))
    if not needed:
        # Wholly inside one overlap band: the later covering tile sees it all.
        covering = [span for span in spans if span[0] <= low and span[1] >= high]
        if covering:
            needed.append(max(covering))
    return needed


def tiles_touching(
    frame_size: tuple[int, int],
    region: tuple[int, int, int, int],
    tile_size: int,
    overlap: int,
) -> tuple[int, int]:
    """(tiles a region makes detection run, tiles in the whole frame)."""

    width, height = frame_size
    columns = _region_spans(width, tile_size, overlap, region[0], region[2])
    rows = _region_spans(height, tile_size, overlap, region[1], region[3])
    total = len(_tile_origins(width, tile_size, overlap)) * len(_tile_origins(height, tile_size, overlap))
    return len(columns) * len(rows), total


def _centred_in(box: np.ndarray, region: tuple[int, int, int, int]) -> bool:
    left, top, right, bottom = _box_bounds(box)
    centre_x, centre_y = (left + right) / 2, (top + bottom) / 2
    return region[0] <= centre_x <= region[2] and region[1] <= centre_y <= region[3]


def _row_bands(length: int, tile_size: int, overlap: int) -> list[tuple[int, int, int, int]]:
    """(start, end, own_start, own_end) of each tile row along one axis; the own
    band is the part no neighbouring row also covers."""

    spans = [(origin, min(length, origin + tile_size)) for origin in _tile_origins(length, tile_size, overlap)]
    return [
        (
            start,
            end,
            spans[index - 1][1] if index > 0 else 0,
            spans[index + 1][0] if index + 1 < len(spans) else length,
        )
        for index, (start, end) in enumerate(spans)
    ]


def _settled_in(box: np.ndarray, band: tuple[int, int, int, int], height: int) -> bool:
    """Whether the box is a full line height clear of the neighbouring rows, so
    detecting only `band`'s row already gives its final box."""

    _left, top, _right, bottom = _box_bounds(box)
    reach = bottom - top
    return (band[1] <= 0 or top >= band[1] + reach) and (
        band[3] >= height or bottom <= band[3] - reach
    )


def _same_text_row(first: np.ndarray, second: np.ndarray) -> bool:
    a_left, a_top, a_right, a_bottom = _box_bounds(first)
    b_left, b_top, b_right, b_bottom = _box_bounds(second)
    a_height, b_height = a_bottom - a_top, b_bottom - b_top
    if min(a_height, b_height) <= 0:
        return False
    if b_height > (b_right - b_left) * 1.35:
        return False
    vertical_overlap = max(0.0, min(a_bottom, b_bottom) - max(a_top, b_top))
    return (
        min(a_height, b_height) / max(a_height, b_height) >= 0.55
        and vertical_overlap / min(a_height, b_height) >= 0.65
    )


def _seam_orphans(
    detections: list[_TileDetection], image_width: int
) -> list[tuple[_TileDetection, str]]:
    """Horizontal lines ending within a line height of an inner tile edge that
    no other tile continues. See docs/internals.md, "PaddleOCR detection and tiles"."""

    orphans: list[tuple[_TileDetection, str]] = []
    for detection in detections:
        left, top, right, bottom = _box_bounds(detection.box)
        height = bottom - top
        if height <= 0 or height > (right - left) * 1.35:
            continue
        tile_left, _tile_top, tile_right, _tile_bottom = detection.tile
        if tile_right < image_width and right >= tile_right - height:
            side = "right"
        elif tile_left > 0 and left <= tile_left + height:
            side = "left"
        else:
            continue
        # Another tile's box overlapping on the same row has seen the line too.
        if any(
            other.tile != detection.tile
            and (
                _detections_share_tile_seam(detection, other)
                or (
                    _same_text_row(detection.box, other.box)
                    and _box_bounds(other.box)[0] < right
                    and _box_bounds(other.box)[2] > left
                )
            )
            for other in detections
        ):
            continue
        orphans.append((detection, side))
    return orphans


def _rescue_strip(
    detection: _TileDetection,
    side: str,
    tile_size: int,
    image_width: int,
    image_height: int,
) -> tuple[int, int, int, int]:
    """A tile-wide band around an orphaned line, one line height above and below,
    starting at most a quarter tile before the seam."""

    left, top, right, bottom = _box_bounds(detection.box)
    height = bottom - top
    reach = tile_size // 4
    if side == "right":
        seam = detection.tile[2]
        strip_left = int(max(left - height, seam - reach))
    else:
        seam = detection.tile[0]
        strip_left = int(min(right + height, seam + reach)) - tile_size
    strip_left = max(0, min(strip_left, image_width - tile_size))
    return (
        strip_left,
        max(0, int(top - height)),
        min(image_width, strip_left + tile_size),
        min(image_height, int(math.ceil(bottom + height))),
    )


def _rescued_line(
    detection: _TileDetection, side: str, strip_boxes: list[np.ndarray]
) -> list[np.ndarray]:
    """The band's boxes if they carry the line past the seam, else none (the
    line really ended there)."""

    left, _top, right, _bottom = _box_bounds(detection.box)
    row = [box for box in strip_boxes if _same_text_row(detection.box, box)]
    joined = [detection.box]
    beyond: list[np.ndarray] = []
    for box in row:
        box_left, _box_top, box_right, _box_bottom = _box_bounds(box)
        if box_left < right and box_right > left:
            joined.append(box)
        elif (box_left >= right) if side == "right" else (box_right <= left):
            beyond.append(box)
    bounds = [_box_bounds(box) for box in joined + beyond]
    if side == "right":
        seam = detection.tile[2]
        crosses = max(bound[2] for bound in bounds) > seam
    else:
        seam = detection.tile[0]
        crosses = min(bound[0] for bound in bounds) < seam
    if not crosses:
        return []
    joined_bounds = [_box_bounds(box) for box in joined]
    return [
        _axis_aligned_box(
            min(bound[0] for bound in joined_bounds),
            min(bound[1] for bound in joined_bounds),
            max(bound[2] for bound in joined_bounds),
            max(bound[3] for bound in joined_bounds),
        ),
        *beyond,
    ]


def _expand_box(
    box: np.ndarray,
    image_width: int,
    image_height: int,
    padding: float,
) -> np.ndarray:
    """Expand an ordered detector quadrilateral before its source crop."""

    points = np.asarray(box, dtype=np.float32).copy()
    if points.shape != (4, 2) or padding <= 0:
        return points
    horizontal = ((points[1] - points[0]) + (points[2] - points[3])) / 2.0
    vertical = ((points[3] - points[0]) + (points[2] - points[1])) / 2.0
    horizontal_norm = float(np.linalg.norm(horizontal))
    vertical_norm = float(np.linalg.norm(vertical))
    if horizontal_norm <= 0 or vertical_norm <= 0:
        return points
    horizontal /= horizontal_norm
    vertical /= vertical_norm
    points[0] -= horizontal * padding + vertical * padding
    points[1] += horizontal * padding - vertical * padding
    points[2] += horizontal * padding + vertical * padding
    points[3] += -horizontal * padding + vertical * padding
    points[:, 0] = np.clip(points[:, 0], 0, max(0, image_width - 1))
    points[:, 1] = np.clip(points[:, 1], 0, max(0, image_height - 1))
    return points


def _is_japanese_character(character: str) -> bool:
    if character == "・":
        # U+30FB is punctuation inside the Katakana block.
        return False
    codepoint = ord(character)
    return (
        0x3040 <= codepoint <= 0x30FF  # Hiragana and Katakana
        or 0x31F0 <= codepoint <= 0x31FF  # Katakana phonetic extensions
        or 0x3400 <= codepoint <= 0x4DBF  # CJK extension A
        or 0x4E00 <= codepoint <= 0x9FFF  # Common CJK ideographs
        or 0xF900 <= codepoint <= 0xFAFF  # CJK compatibility ideographs
        or 0xFF66 <= codepoint <= 0xFF9F  # Half-width Katakana
        or character in "々〆〻ヵヶ"
    )


def _japanese_text_quality(text: str) -> tuple[int, float]:
    japanese = sum(_is_japanese_character(character) for character in text)
    letters_and_numbers = sum(character.isalnum() for character in text)
    return japanese, japanese / max(1, letters_and_numbers)


def _chinese_text_quality(text: str) -> tuple[int, float]:
    hanzi = sum(_is_kanji_character(character) for character in text)
    letters_and_numbers = sum(character.isalnum() for character in text)
    return hanzi, hanzi / max(1, letters_and_numbers)


def _looks_like_dark_scene_text(image: np.ndarray) -> bool:
    """Identify bright subtitle/game text drawn over a predominantly dark crop."""

    if image.size == 0 or image.ndim not in (2, 3):
        return False
    if image.ndim == 3:
        if image.shape[2] < 3:
            return False
        # OCR images use OpenCV's BGR channel order.
        luminance = (
            image[..., 0].astype(np.float32) * 0.114
            + image[..., 1].astype(np.float32) * 0.587
            + image[..., 2].astype(np.float32) * 0.299
        )
    else:
        luminance = image.astype(np.float32)
    median = float(np.median(luminance))
    bright_fraction = float(np.mean(luminance >= 200.0))
    dark_fraction = float(np.mean(luminance <= 80.0))
    return (
        median <= 135.0
        and 0.02 <= bright_fraction <= 0.55
        and dark_fraction >= 0.20
        and float(np.percentile(luminance, 95)) >= 200.0
    )


def _select_recognition_result(
    candidates: list[tuple[str, float]],
) -> tuple[str, float]:
    """Prefer agreement between image views before model confidence."""

    valid = [
        (text.strip(), float(score))
        for text, score in candidates
        if text.strip() and math.isfinite(float(score))
    ]
    if not valid:
        return "", 0.0
    votes: dict[str, int] = {}
    for text, _score in valid:
        votes[text] = votes.get(text, 0) + 1
    return max(valid, key=lambda item: (votes[item[0]], item[1]))


def _repair_contextual_ocr_confusions(text: str) -> str:
    """Repair observed radical-loss errors only in unambiguous word contexts."""

    repairs = (
        ("妻い", "凄い"),
        ("渡い", "凄い"),
        ("・っ掛かり", "引っ掛かり"),
    )
    for mistaken, corrected in repairs:
        text = text.replace(mistaken, corrected)
    return text


def normalize_punctuation_runs(text: str) -> str:
    """Collapse spelled-out dots back into one … per glyph, so the character
    count matches the glyphs on the line."""

    return re.sub(
        r"[．.]{3,}",
        lambda run: "…" * (len(run.group()) // 3) + "．" * (len(run.group()) % 3),
        text,
    )


def _is_kanji_character(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
    )


def _regions_are_adjacent(first: TextRegion, second: TextRegion) -> bool:
    if first.vertical != second.vertical:
        return False
    if not any(_is_japanese_character(character) for character in first.text):
        return False
    if not any(_is_japanese_character(character) for character in second.text):
        return False

    a_left, a_top, a_right, a_bottom = first.bounds
    b_left, b_top, b_right, b_bottom = second.bounds
    a_width, a_height = a_right - a_left, a_bottom - a_top
    b_width, b_height = b_right - b_left, b_bottom - b_top
    if min(a_width, a_height, b_width, b_height) <= 0:
        return False

    if first.vertical:
        width_ratio = min(a_width, b_width) / max(a_width, b_width)
        horizontal_overlap = max(0.0, min(a_right, b_right) - max(a_left, b_left))
        overlap_ratio = horizontal_overlap / min(a_width, b_width)
        earlier, later = (
            ((a_top, a_bottom), (b_top, b_bottom))
            if a_top <= b_top
            else ((b_top, b_bottom), (a_top, a_bottom))
        )
        gap = later[0] - earlier[1]
        maximum_gap = max(6.0, min(48.0, max(a_width, b_width) * 0.85))
        maximum_overlap = min(a_height, b_height) * 0.3
        return (
            width_ratio >= 0.55
            and overlap_ratio >= 0.55
            and -maximum_overlap <= gap <= maximum_gap
        )

    height_ratio = min(a_height, b_height) / max(a_height, b_height)
    vertical_overlap = max(0.0, min(a_bottom, b_bottom) - max(a_top, b_top))
    overlap_ratio = vertical_overlap / min(a_height, b_height)
    earlier, later = (
        ((a_left, a_right), (b_left, b_right))
        if a_left <= b_left
        else ((b_left, b_right), (a_left, a_right))
    )
    gap = later[0] - earlier[1]
    maximum_gap = max(6.0, min(48.0, max(a_height, b_height) * 0.85))
    maximum_overlap = min(a_width, b_width) * 0.3
    return (
        height_ratio >= 0.55
        and overlap_ratio >= 0.55
        and -maximum_overlap <= gap <= maximum_gap
    )


def _shared_character_count(
    first: TextRegion, second: TextRegion, accumulated: str, text: str
) -> int:
    """How many leading characters of *text* the previous, overlapping box already
    read; only text inside the pixel overlap can be dropped."""

    a_left, a_top, a_right, a_bottom = first.bounds
    b_left, b_top, b_right, b_bottom = second.bounds
    if first.vertical:
        overlap = min(a_bottom, b_bottom) - max(a_top, b_top)
        extent = a_bottom - a_top
    else:
        overlap = min(a_right, b_right) - max(a_left, b_left)
        extent = a_right - a_left
    if overlap <= 0 or extent <= 0 or not first.text or not text:
        return 0
    character_extent = extent / max(1, len(first.text))
    if character_extent <= 0:
        return 0
    # Small kana and punctuation take about half a cell, so bound by that.
    limit = min(
        len(accumulated),
        len(text),
        int(overlap / (character_extent * 0.5)) + 1,
    )
    for length in range(limit, 0, -1):
        if accumulated.endswith(text[:length]):
            return length
    return 0


def _join_region_text(ordered: list[TextRegion]) -> str:
    joined = ordered[0].text
    previous = ordered[0]
    for region in ordered[1:]:
        shared = _shared_character_count(previous, region, joined, region.text)
        joined += region.text[shared:]
        previous = region
    return joined


def _merge_adjacent_regions(regions: list[TextRegion]) -> tuple[TextRegion, ...]:
    """Join OCR fragments that form one horizontal line or vertical column."""

    if len(regions) < 2:
        return tuple(regions)
    parents = list(range(len(regions)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(first: int, second: int) -> None:
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    for first_index, first in enumerate(regions):
        for second_index in range(first_index + 1, len(regions)):
            if _regions_are_adjacent(first, regions[second_index]):
                union(first_index, second_index)

    groups: dict[int, list[TextRegion]] = {}
    for index, region in enumerate(regions):
        groups.setdefault(find(index), []).append(region)

    merged: list[TextRegion] = []
    for group in groups.values():
        if len(group) == 1:
            merged.append(group[0])
            continue
        vertical = group[0].vertical
        ordered = sorted(
            group,
            key=(
                (lambda region: (region.bounds[1], -region.bounds[0]))
                if vertical
                else (lambda region: (region.bounds[0], region.bounds[1]))
            ),
        )
        left = min(region.bounds[0] for region in ordered)
        top = min(region.bounds[1] for region in ordered)
        right = max(region.bounds[2] for region in ordered)
        bottom = max(region.bounds[3] for region in ordered)
        total_characters = sum(max(1, len(region.text)) for region in ordered)
        confidence = sum(
            region.confidence * max(1, len(region.text)) for region in ordered
        ) / total_characters
        merged.append(
            TextRegion(
                polygon=(
                    Point(left, top),
                    Point(right, top),
                    Point(right, bottom),
                    Point(left, bottom),
                ),
                text=_join_region_text(ordered),
                confidence=confidence,
                vertical=vertical,
            )
        )
    return tuple(sorted(merged, key=lambda region: (region.bounds[1], region.bounds[0])))


def _array_digest(array: np.ndarray) -> bytes:
    """Hash an image array without retaining its pixel buffer."""

    contiguous = np.ascontiguousarray(array)
    digest = blake2b(digest_size=16)
    digest.update(str(contiguous.dtype).encode("ascii"))
    digest.update(np.asarray(contiguous.shape, dtype=np.int64).tobytes())
    digest.update(memoryview(contiguous))
    return digest.digest()


def _cache_get(cache: OrderedDict, key: bytes):
    try:
        value = cache.pop(key)
    except KeyError:
        return None
    cache[key] = value
    return value


def _cache_put(cache: OrderedDict, key: bytes, value, limit: int) -> None:
    if limit <= 0:
        return
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > limit:
        cache.popitem(last=False)


class PaddleOcrBackend:
    """PaddleOCR v3 Japanese detection/recognition through ONNX Runtime."""

    name = "PaddleOCR Japanese (offline)"
    # Whether each box is read on its own, so reading lines early can't change them.
    # PaddleOCR reads one padded batch.
    reads_lines_alone = False
    language = JAPANESE

    def __init__(self, config: Config, language: str = JAPANESE):
        try:
            import cv2
            from pponnxcr import TextDetector, TextRecognizer
            from pponnxcr.predict_system import perspective_crop
        except Exception as exc:  # pragma: no cover - dependency diagnostic
            raise OcrUnavailable(f"PaddleOCR runtime is unavailable: {exc}") from exc
        self.cv2 = cv2
        self._crop = perspective_crop
        self.language = language
        # pponnxcr's own name for its simplified-Chinese models.
        models = "zhs" if language == CHINESE else "ja"
        if language == CHINESE:
            self.name = "PaddleOCR Chinese (offline)"
        self._detector = TextDetector(
            models,
            box_thresh=float(config.get("ocr.box_threshold", 0.55)),
            unclip_ratio=float(config.get("ocr.unclip_ratio", 1.6)),
        )
        self._recognizer = TextRecognizer(models)
        self._confidence = float(config.get("ocr.confidence", 0.48))
        self._tile_size, self._tile_overlap = tile_settings(config)
        self._japanese_only = bool(config.get("ocr.japanese_only", True))
        self._japanese_confidence = max(
            self._confidence, float(config.get("ocr.japanese_confidence", 0.60))
        )
        self._fragment_confidence = max(
            self._confidence, float(config.get("ocr.fragment_confidence", 0.68))
        )
        self._single_kanji_confidence = max(
            self._fragment_confidence,
            float(config.get("ocr.single_kanji_confidence", 0.80)),
        )
        self._minimum_japanese_characters = max(
            1, int(config.get("ocr.minimum_japanese_characters", 2))
        )
        self._minimum_japanese_ratio = float(config.get("ocr.minimum_japanese_ratio", 0.5))
        self._scene_text_fallback = bool(
            config.get("ocr.scene_text_fallback", True)
        )
        self._scene_text_threshold = max(
            0, min(255, int(config.get("ocr.scene_text_threshold", 180)))
        )
        self._scene_text_secondary_threshold = max(
            0,
            min(255, int(config.get("ocr.scene_text_secondary_threshold", 160))),
        )
        self._detection_cache_limit = max(
            0, int(config.get("ocr.detection_cache_entries", 32))
        )
        self._recognition_cache_limit = max(
            0, int(config.get("ocr.recognition_cache_entries", 2048))
        )
        self._detection_cache: OrderedDict[bytes, tuple[np.ndarray, ...]] = OrderedDict()
        self._recognition_cache: OrderedDict[bytes, tuple[str, float]] = OrderedDict()
        self._lock = threading.Lock()

    def _detect_boxes(
        self,
        image: np.ndarray,
        cancelled: Callable[[], bool] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> list[np.ndarray] | None:
        """Text boxes in `image`; None if `cancelled` said stop between tiles.
        With `region`, only the full frame's tiles it needs run, and only boxes
        centred in it are returned."""

        height, width = image.shape[:2]
        size, overlap = self._tile_size, self._tile_overlap
        if region is None:
            rows = [(top, min(height, top + size)) for top in _tile_origins(height, size, overlap)]
            columns = [(left, min(width, left + size)) for left in _tile_origins(width, size, overlap)]
        else:
            rows = _region_spans(height, size, overlap, region[1], region[3])
            columns = _region_spans(width, size, overlap, region[0], region[2])
        detections: list[_TileDetection] = []
        for top, tile_bottom in rows:
            for left, tile_right in columns:
                if cancelled is not None and cancelled():
                    return None
                tile_bounds = (left, top, tile_right, tile_bottom)
                detections.extend(
                    _TileDetection(box, tile_bounds)
                    for box in self._detect_tile(image, *tile_bounds)
                )
        # Re-detect lines a neighbouring tile failed to continue, in a band across the seam.
        orphaned: list[_TileDetection] = []
        rescued: list[np.ndarray] = []
        for detection, side in _seam_orphans(detections, width):
            if cancelled is not None and cancelled():
                return None
            strip = _rescue_strip(detection, side, self._tile_size, width, height)
            replacement = _rescued_line(
                detection, side, self._detect_tile(image, *strip)
            )
            if replacement:
                orphaned.append(detection)
                rescued.extend(replacement)
        if not rescued:
            boxes = _reconstruct_tile_seams(detections)
        else:
            kept = [
                detection
                for detection in detections
                if not any(detection is orphan for orphan in orphaned)
            ]
            boxes = _deduplicate_boxes(_reconstruct_tile_seams(kept) + rescued)
        if region is None:
            return boxes
        return [box for box in boxes if _centred_in(box, region)]

    def _detect_tile(
        self, image: np.ndarray, left: int, top: int, right: int, bottom: int
    ) -> list[np.ndarray]:
        tile = image[top:bottom, left:right]
        key = _array_digest(tile)
        cached_boxes = _cache_get(self._detection_cache, key)
        if cached_boxes is None:
            detected, _ = self._detector(tile)
            cached_boxes = tuple(
                np.asarray(raw_box, dtype=np.float32).copy()
                for raw_box in (() if detected is None else detected)
            )
            _cache_put(
                self._detection_cache,
                key,
                cached_boxes,
                self._detection_cache_limit,
            )
        offset = np.asarray([left, top], dtype=np.float32)
        return [raw_box + offset for raw_box in cached_boxes]

    def _recognize_boxes(
        self, image: np.ndarray, boxes: list[np.ndarray]
    ) -> list[tuple[str, float, bool]]:
        candidates: list[np.ndarray] = []
        candidate_owners: list[int] = []
        candidate_keys: list[bytes] = []
        vertical_flags: list[bool] = []
        recognized: list[list[tuple[str, float]]] = [[] for _box in boxes]
        for index, box in enumerate(boxes):
            width, height = _box_dimensions(box)
            vertical = height > width * 1.35
            vertical_flags.append(vertical)
            source_padding = max(2, min(10, round(min(width, height) * 0.15)))
            expanded_box = _expand_box(
                box,
                image.shape[1],
                image.shape[0],
                source_padding,
            )
            crop = self._crop(image, expanded_box)
            if crop.size == 0:
                continue
            padding = max(2, min(8, round(min(crop.shape[:2]) * 0.2)))
            crop = self.cv2.copyMakeBorder(
                crop,
                padding,
                padding,
                padding,
                padding,
                self.cv2.BORDER_REPLICATE,
            )
            orientations = [crop]
            if vertical:
                orientations = [
                    self.cv2.rotate(crop, self.cv2.ROTATE_90_CLOCKWISE),
                    self.cv2.rotate(crop, self.cv2.ROTATE_90_COUNTERCLOCKWISE),
                ]
            for orientation in orientations:
                views = [orientation]
                if getattr(self, "_scene_text_fallback", False) and _looks_like_dark_scene_text(
                    orientation
                ):
                    gray = self.cv2.cvtColor(orientation, self.cv2.COLOR_BGR2GRAY)
                    thresholds = dict.fromkeys(
                        (
                            getattr(self, "_scene_text_secondary_threshold", 160),
                            getattr(self, "_scene_text_threshold", 180),
                        )
                    )
                    for threshold in thresholds:
                        _used_threshold, binary = self.cv2.threshold(
                            gray,
                            threshold,
                            255,
                            self.cv2.THRESH_BINARY,
                        )
                        clean = self.cv2.cvtColor(
                            self.cv2.bitwise_not(binary), self.cv2.COLOR_GRAY2BGR
                        )
                        views.append(clean)
                for view in views:
                    key = _array_digest(view)
                    cached_result = _cache_get(self._recognition_cache, key)
                    if cached_result is not None:
                        recognized[index].append(cached_result)
                        continue
                    candidates.append(view)
                    candidate_owners.append(index)
                    candidate_keys.append(key)

        if candidates:
            results, _ = self._recognizer(candidates)
            for owner, key, result in zip(candidate_owners, candidate_keys, results):
                text, score = str(result[0]).strip(), float(result[1])
                cached_result = (text, score)
                _cache_put(
                    self._recognition_cache,
                    key,
                    cached_result,
                    self._recognition_cache_limit,
                )
                recognized[owner].append(cached_result)
        selected: list[tuple[str, float, bool]] = []
        for candidates_for_box, vertical in zip(recognized, vertical_flags):
            text, score = _select_recognition_result(candidates_for_box)
            # The repairs are Japanese words.
            if self.language != CHINESE:
                text = _repair_contextual_ocr_confusions(text)
            selected.append((normalize_punctuation_runs(text), score, vertical))
        return selected

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]:
        bgr = self._bgr(image)
        with self._lock:
            boxes = self._detect_boxes(bgr)
            if not boxes:
                return ()
            results = self._recognize_boxes(bgr, boxes)
        return self._regions(boxes, results)

    def _bgr(self, image: Image.Image) -> np.ndarray:
        rgb = np.asarray(image.convert("RGB"))
        return self.cv2.cvtColor(rgb, self.cv2.COLOR_RGB2BGR)

    def recognize_progressively(
        self,
        image: Image.Image,
        priority: Callable[[], tuple[float, float] | None] | None = None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[TextRegion, ...] | None:
        """recognize(), reading the line nearest `priority()` first and reporting
        partial pages to `on_progress`; None if cancelled. The final page is
        always recognize()'s. See docs/internals.md, "Progressive recognition"."""

        stop = cancelled or (lambda: False)
        bgr = self._bgr(image)
        with self._lock:
            if stop():
                return None
            early: list = []
            if region is None and priority is not None and self.reads_lines_alone:
                band = self._detect_pointer_row(bgr, priority, stop)
                if band is False:
                    return None
                if band is not None:
                    row_boxes = self._detect_boxes(bgr, stop, band)
                    if row_boxes is None:
                        return None
                    settled = [
                        index
                        for index, box in enumerate(row_boxes)
                        if _settled_in(box, band, bgr.shape[0])
                    ]
                    early = self._read_early(bgr, row_boxes, settled, priority, on_progress, stop)
                    if early is None:
                        return None
            boxes = self._detect_boxes(bgr, stop, region)
            if boxes is None:
                return None
            if not boxes:
                return ()
            results = self._recognize_progressively(
                bgr, boxes, priority, on_progress, stop, early
            )
            if results is None:
                return None
        return self._regions(boxes, results)

    def _detect_pointer_row(
        self,
        image: np.ndarray,
        priority: Callable[[], tuple[float, float] | None],
        cancelled: Callable[[], bool],
    ) -> tuple[int, int, int, int] | None | bool:
        """Detect the tile row under the pointer first (the bottom row until the
        pointer is known); its own band, None if no row can go first, False if cancelled."""

        height, width = image.shape[:2]
        size, overlap = self._tile_size, self._tile_overlap
        rows = _row_bands(height, size, overlap)
        columns = [(left, min(width, left + size)) for left in _tile_origins(width, size, overlap)]
        if len(rows) < 2 or self._detection_cache_limit < 2 * len(rows) * len(columns):
            return None
        pending = [list(columns) for _row in rows]
        while True:
            if cancelled():
                return False
            point = priority()
            row = None
            if point is not None:
                row = next(
                    (
                        index
                        for index, (_start, _end, own_start, own_end) in enumerate(rows)
                        if own_start <= point[1] < own_end
                    ),
                    None,
                )
            if row is not None and not pending[row]:
                return (0, rows[row][2], width, rows[row][3])
            if row is None:
                unfinished = [index for index, tiles in enumerate(pending) if tiles]
                if not unfinished:
                    return None
                row = unfinished[-1]
            left, right = pending[row].pop(0)
            self._detect_tile(image, left, rows[row][0], right, rows[row][1])

    def _read_early(
        self,
        image: np.ndarray,
        boxes: list[np.ndarray],
        indices: list[int],
        priority: Callable[[], tuple[float, float] | None],
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None,
        cancelled: Callable[[], bool],
    ) -> list | None:
        """Read `indices` ahead of the rest of detection; only backends that read
        lines alone do."""

        del image, boxes, indices, priority, on_progress, cancelled
        return []

    def _recognize_progressively(
        self,
        image: np.ndarray,
        boxes: list[np.ndarray],
        priority: Callable[[], tuple[float, float] | None] | None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None,
        cancelled: Callable[[], bool],
        early: Sequence = (),
    ) -> list[tuple[str, float, bool]] | None:
        # The batch's make-up can change a line's result, so read it whole.
        del priority, on_progress, early
        if cancelled():
            return None
        return self._recognize_boxes(image, boxes)

    def warm_up(self) -> None:
        """Run each model once, so the first real scan does not pay for it."""

        blank = np.full((64, 256, 3), 255, dtype=np.uint8)
        self._detector(blank)
        self._recognizer([blank])

    def _regions(
        self,
        boxes: Sequence[np.ndarray],
        results: Sequence[tuple[str, float, bool]],
    ) -> tuple[TextRegion, ...]:
        """Recognised boxes to finished regions: filter, merge, filter again.
        Shared by every full and partial page, so they cannot disagree."""

        # The "japanese_*" settings filter whichever language is read.
        if self.language == CHINESE:
            text_quality, in_script = _chinese_text_quality, _is_kanji_character
        else:
            text_quality, in_script = _japanese_text_quality, _is_japanese_character
        output: list[TextRegion] = []
        for box, (text, score, vertical) in zip(boxes, results):
            if not text or score < self._confidence:
                continue
            if self._japanese_only:
                japanese_count, japanese_ratio = text_quality(text)
                if (
                    japanese_count < 1
                    or japanese_ratio < self._minimum_japanese_ratio
                ):
                    continue
            points = tuple(Point(float(point[0]), float(point[1])) for point in box)
            output.append(
                TextRegion(
                    polygon=points,  # type: ignore[arg-type]
                    text=text,
                    confidence=score,
                    vertical=vertical,
                )
            )
        merged = _merge_adjacent_regions(output)
        if not self._japanese_only:
            return merged
        filtered: list[TextRegion] = []
        for region in merged:
            japanese_count, japanese_ratio = text_quality(region.text)
            if japanese_ratio < self._minimum_japanese_ratio:
                continue
            if (
                japanese_count >= self._minimum_japanese_characters
                and region.confidence >= self._japanese_confidence
            ):
                filtered.append(region)
                continue
            visible = [character for character in region.text if in_script(character)]
            if (
                japanese_count == 1
                and len(visible) == 1
                and _is_kanji_character(visible[0])
                and region.confidence >= self._single_kanji_confidence
            ):
                filtered.append(region)
        return tuple(filtered)


class TesseractBackend:
    """Fallback OCR that reads Tesseract TSV bounding boxes."""

    name = "Tesseract Japanese (offline fallback)"

    def __init__(self, config: Config):
        import shutil

        executable = shutil.which("tesseract")
        if not executable:
            raise OcrUnavailable("Tesseract is not available")
        self.executable = executable
        self.confidence = float(config.get("ocr.confidence", 0.48)) * 100

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]:
        import csv
        import io
        import subprocess
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".png") as source:
            image.save(source.name)
            environment = os.environ.copy()
            process = subprocess.run(
                [self.executable, source.name, "stdout", "-l", "jpn+jpn_vert", "--psm", "11", "tsv"],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )
        if process.returncode:
            raise RuntimeError(process.stderr.strip() or "Tesseract failed")
        grouped: dict[tuple[str, str, str], list[dict[str, str]]] = {}
        for row in csv.DictReader(io.StringIO(process.stdout), delimiter="\t"):
            text = row.get("text", "").strip()
            try:
                confidence = float(row.get("conf", "-1"))
            except ValueError:
                continue
            if text and confidence >= self.confidence:
                key = (row.get("block_num", ""), row.get("par_num", ""), row.get("line_num", ""))
                grouped.setdefault(key, []).append(row)
        output: list[TextRegion] = []
        for words in grouped.values():
            left = min(int(word["left"]) for word in words)
            top = min(int(word["top"]) for word in words)
            right = max(int(word["left"]) + int(word["width"]) for word in words)
            bottom = max(int(word["top"]) + int(word["height"]) for word in words)
            text = "".join(word["text"].strip() for word in words)
            vertical = (bottom - top) > (right - left) * 1.35
            score = sum(float(word["conf"]) for word in words) / len(words) / 100
            output.append(
                TextRegion(
                    polygon=(Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom)),
                    text=text,
                    confidence=score,
                    vertical=vertical,
                )
            )
        return tuple(output)


def _manga_backend(config: Config) -> OcrBackend:
    """Construct the MangaOCR backend (mangaocr.py imports this module)."""

    try:
        from .mangaocr import MangaOcrBackend
    except Exception as exc:  # pragma: no cover - dependency diagnostic
        raise OcrUnavailable(f"MangaOCR backend is unavailable: {exc}") from exc
    return MangaOcrBackend(config)


def _meiki_backend(config: Config) -> OcrBackend:
    """Construct the MeikiOCR backend (meiki.py imports this module)."""

    try:
        from .meiki import MeikiBackend
    except Exception as exc:  # pragma: no cover - dependency diagnostic
        raise OcrUnavailable(f"MeikiOCR backend is unavailable: {exc}") from exc
    return MeikiBackend(config)


class OcrEngine:
    def __init__(self, config: Config):
        self.config = config
        self.backend: OcrBackend | None = None
        self.error = ""
        self._load_lock = threading.Lock()

    def load(self) -> OcrBackend:
        if self.backend is not None:
            return self.backend
        with self._load_lock:
            if self.backend is not None:
                return self.backend
            if selected_language(self.config) == CHINESE:
                # The only engine with a Chinese model.
                try:
                    self.backend = PaddleOcrBackend(self.config, CHINESE)
                except OcrUnavailable as exc:
                    self.error = str(exc)
                    raise
                self.error = ""
                return self.backend
            requested = self.config.get("ocr.backend", "paddle")
            errors: list[str] = []
            if requested == "meiki":
                # Optional: without its models the default pipeline reads.
                try:
                    self.backend = _meiki_backend(self.config)
                    self.error = ""
                    return self.backend
                except OcrUnavailable as exc:
                    errors.append(str(exc))
                    requested = "auto"
            constructors = (
                (_manga_backend, "manga"),
                (PaddleOcrBackend, "paddle"),
                (TesseractBackend, "tesseract"),
            )
            for constructor, identifier in constructors:
                if requested not in (identifier, "auto") and identifier != "tesseract":
                    continue
                try:
                    self.backend = constructor(self.config)
                    self.error = ""
                    return self.backend
                except OcrUnavailable as exc:
                    errors.append(str(exc))
            self.error = "; ".join(errors) or "No local OCR backend is available"
            raise OcrUnavailable(self.error)

    def recognize(self, image: Image.Image) -> tuple[TextRegion, ...]:
        return self.load().recognize(image)

    def recognize_progressively(
        self,
        image: Image.Image,
        priority: Callable[[], tuple[float, float] | None] | None = None,
        on_progress: Callable[[tuple[TextRegion, ...]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[TextRegion, ...] | None:
        backend = self.load()
        progressive = getattr(backend, "recognize_progressively", None)
        if progressive is None:
            if cancelled is not None and cancelled():
                return None
            regions = backend.recognize(image)
            if region is None:
                return regions
            return tuple(
                item for item in regions
                if _centred_in(np.asarray([[p.x, p.y] for p in item.polygon]), region)
            )
        return progressive(image, priority, on_progress, cancelled, region)

    def warm_up(self) -> None:
        backend = self.load()
        warm = getattr(backend, "warm_up", None)
        if warm is not None:
            warm()


def backend_diagnostics() -> dict[str, str]:
    details: dict[str, str] = {}
    try:
        import onnxruntime

        details["onnxruntime"] = onnxruntime.__version__
    except Exception as exc:
        details["onnxruntime"] = f"unavailable: {exc}"
    try:
        import cv2

        details["opencv"] = cv2.__version__
    except Exception as exc:
        details["opencv"] = f"unavailable: {exc}"
    try:
        import pponnxcr

        details["paddle_models"] = str(Path(pponnxcr.__file__).resolve().parent / "model")
    except Exception as exc:
        details["paddle_models"] = f"unavailable: {exc}"
    return details
