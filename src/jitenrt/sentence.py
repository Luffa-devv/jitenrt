"""The sentence a hovered character belongs to, assembled from recognised lines.
The rules are described in docs/internals.md, "Sentence assembly"."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .language import CHINESE, JAPANESE
from .models import TextRegion

# Ends a sentence, with any closing brackets that follow it.
TERMINATORS = frozenset("。！？!?．｡")
CLOSERS = frozenset("」』）)】〉》〕］]”’\"'")
# Chinese adds the small-form stops and the vertical-text quotes.
CHINESE_TERMINATORS = TERMINATORS | frozenset("﹒﹗﹖")
CHINESE_CLOSERS = CLOSERS | frozenset("﹂﹄〞")
_LEADING_SPACE = " 　"


def _punctuation(language: str) -> tuple[frozenset[str], frozenset[str]]:
    if language == CHINESE:
        return CHINESE_TERMINATORS, CHINESE_CLOSERS
    return TERMINATORS, CLOSERS

# Distances below are in line heights; heights compare detection boxes, not ink.
_SAME_HEIGHT = 1.5
_MOST_LINE_GAP = 1.3
_MOST_LINE_OVERLAP = 0.3
_SAME_MARGIN = 1.5
_MOST_ROW_GAP = 1.0


@dataclass(frozen=True)
class Sentence:
    """A sentence, the hovered character's offset in it, and its source lines
    as (region index, first character, end)."""

    text: str
    start: int
    pieces: tuple[tuple[int, int, int], ...]


def _height(bounds) -> float:
    return max(1.0, bounds[3] - bounds[1])


def _terminated(text: str, language: str = JAPANESE) -> bool:
    """Whether `text` ends a sentence, closing brackets after the end allowed."""

    terminators, closers = _punctuation(language)
    stripped = text.rstrip(_LEADING_SPACE)
    while stripped and stripped[-1] in closers:
        stripped = stripped[:-1]
    return bool(stripped) and stripped[-1] in terminators


def _same_size(first: TextRegion, second: TextRegion) -> bool:
    ratio = _height(first.bounds) / _height(second.bounds)
    return 1 / _SAME_HEIGHT <= ratio <= _SAME_HEIGHT


def _shares_row(first, second) -> bool:
    shared = min(first[3], second[3]) - max(first[1], second[1])
    return shared >= 0.6 * min(_height(first), _height(second))


def _same_row(first: TextRegion, second: TextRegion) -> bool:
    """Two pieces of one line: same size, same row, nearly touching."""

    one, other = first.text_bounds, second.text_bounds
    if first.vertical or second.vertical or not _same_size(first, second) or not _shares_row(one, other):
        return False
    height = (_height(one) + _height(other)) / 2
    gap = max(one[0], other[0]) - min(one[2], other[2])
    return gap <= _MOST_ROW_GAP * height


def _continues(above: TextRegion, below: TextRegion, language: str = JAPANESE) -> bool:
    """Whether `below` is the next line of the text `above` began."""

    upper, lower = above.text_bounds, below.text_bounds
    if above.vertical or below.vertical or not _same_size(above, below):
        return False
    height = (_height(upper) + _height(lower)) / 2
    gap = lower[1] - upper[3]
    if not -_MOST_LINE_OVERLAP * height <= gap <= _MOST_LINE_GAP * height:
        return False
    if min(upper[2], lower[2]) <= max(upper[0], lower[0]):
        return False
    if _terminated(above.text, language):
        return False
    aligned = abs(upper[0] - lower[0]) <= _SAME_MARGIN * height
    wrapped = (upper[2] - upper[0]) >= (lower[2] - lower[0])
    return aligned or wrapped


def block_of(regions: Sequence[TextRegion], index: int, language: str = JAPANESE) -> list[int]:
    """The regions in one run of text with region `index`, in reading order."""

    members = {index}
    frontier = [index]
    while frontier:
        current = regions[frontier.pop()]
        for other_index, other in enumerate(regions):
            if other_index in members or not other.text:
                continue
            linked = (
                _same_row(current, other)
                or _continues(current, other, language)
                or _continues(other, current, language)
            )
            if linked:
                members.add(other_index)
                frontier.append(other_index)
    rows: list[list[int]] = []
    for item in sorted(members, key=lambda member: regions[member].text_bounds[1]):
        bounds = regions[item].text_bounds
        row = next((row for row in rows if _shares_row(regions[row[0]].text_bounds, bounds)), None)
        if row is None:
            rows.append([item])
        else:
            row.append(item)
    return [item for row in rows for item in sorted(row, key=lambda member: regions[member].text_bounds[0])]


def sentence_ends(text: str, language: str = JAPANESE) -> list[int]:
    """Positions just past each sentence end in `text`, closers included."""

    terminators, closers = _punctuation(language)
    ends = []
    position = 0
    while position < len(text):
        if text[position] in terminators:
            position += 1
            while position < len(text) and (text[position] in terminators or text[position] in closers):
                position += 1
            ends.append(position)
        else:
            position += 1
    return ends


def sentence_at(
    regions: Sequence[TextRegion], index: int, character: int, language: str = JAPANESE
) -> Sentence | None:
    """The sentence containing `character` of region `index`."""

    if not 0 <= index < len(regions) or not 0 <= character < len(regions[index].text):
        return None
    order = block_of(regions, index, language)
    text = ""
    offsets: dict[int, int] = {}
    for item in order:
        offsets[item] = len(text)
        text += regions[item].text
    hovered = offsets[index] + character
    begin = 0
    end = len(text)
    for stop in sentence_ends(text, language):
        if stop <= hovered:
            begin = stop
        else:
            end = stop
            break
    while begin < hovered and text[begin] in _LEADING_SPACE:
        begin += 1
    pieces = []
    for item in order:
        first = offsets[item]
        last = first + len(regions[item].text)
        low, high = max(first, begin), min(last, end)
        if low < high:
            pieces.append((item, low - first, high - first))
    return Sentence(text=text[begin:end], start=hovered - begin, pieces=tuple(pieces))
