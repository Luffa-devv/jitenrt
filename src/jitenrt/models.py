from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class TextRegion:
    polygon: tuple[Point, Point, Point, Point]
    text: str
    confidence: float
    vertical: bool = False
    # The measured ink box; `bounds` stays the detection box recognition cropped.
    ink_bounds: tuple[float, float, float, float] | None = None
    # Character boundaries measured from the ink: len(text) + 1 offsets from the
    # start of `text_bounds` along the line. None falls back to even division.
    character_edges: tuple[float, ...] | None = None
    # Per character, the recogniser's (character, probability) runner-ups; kanji only.
    character_alternatives: tuple[tuple[tuple[str, float], ...], ...] | None = None

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        xs = [point.x for point in self.polygon]
        ys = [point.y for point in self.polygon]
        return min(xs), min(ys), max(xs), max(ys)

    @property
    def text_bounds(self) -> tuple[float, float, float, float]:
        """The box a reader would draw around this text."""

        return self.ink_bounds or self.bounds

    @property
    def alternatives(self) -> tuple[tuple[tuple[str, float], ...], ...] | None:
        """Runner-ups per character, if they still describe this text."""

        alternatives = self.character_alternatives
        if alternatives is None or len(alternatives) != len(self.text):
            return None
        return alternatives

    @property
    def _edges(self) -> tuple[float, ...] | None:
        """Measured character boundaries, if they match the text they describe."""

        edges = self.character_edges
        if edges is None or len(edges) != len(self.text) + 1:
            return None
        return edges

    def character_at(self, x: float, y: float) -> int | None:
        if not self.text:
            return None
        left, top, right, bottom = self.text_bounds
        if not (left <= x <= right and top <= y <= bottom):
            return None
        extent = (bottom - top) if self.vertical else (right - left)
        if extent <= 0:
            return 0
        offset = (y - top) if self.vertical else (x - left)
        edges = self._edges
        if edges is not None:
            return min(
                len(self.text) - 1, max(0, bisect_right(edges, offset) - 1)
            )
        return min(len(self.text) - 1, max(0, int(offset / extent * len(self.text))))

    def span_bounds(self, start: int, length: int) -> tuple[float, float, float, float]:
        left, top, right, bottom = self.text_bounds
        count = max(1, len(self.text))
        start = min(count - 1, max(0, start))
        end = min(count, max(start + 1, start + length))
        edges = self._edges
        if edges is not None:
            first, last = edges[start], edges[end]
        else:
            extent = (bottom - top) if self.vertical else (right - left)
            first, last = extent * start / count, extent * end / count
        if self.vertical:
            return left, top + first, right, top + last
        return left + first, top, left + last, bottom

    def translated(self, offset_x: float, offset_y: float) -> "TextRegion":
        """Return this OCR region in a parent image's coordinate space."""

        return TextRegion(
            polygon=tuple(
                Point(point.x + offset_x, point.y + offset_y) for point in self.polygon
            ),
            text=self.text,
            confidence=self.confidence,
            vertical=self.vertical,
            ink_bounds=(
                None
                if self.ink_bounds is None
                else (
                    self.ink_bounds[0] + offset_x,
                    self.ink_bounds[1] + offset_y,
                    self.ink_bounds[2] + offset_x,
                    self.ink_bounds[3] + offset_y,
                )
            ),
            # Offsets along the line, so moving the line does not move them.
            character_edges=self.character_edges,
            character_alternatives=self.character_alternatives,
        )


@dataclass(frozen=True)
class Example:
    """A sentence illustrating a sense; `keyword` is the word as inflected in it."""

    japanese: str
    english: str = ""
    keyword: str = ""


@dataclass(frozen=True)
class Sense:
    """One numbered meaning of a headword, with its own examples and notes."""

    glosses: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    examples: tuple[Example, ...] = ()
    notes: tuple[str, ...] = ()
    references: tuple[str, ...] = ()


@dataclass(frozen=True)
class WordForm:
    """A written form or reading variant, with why it is set apart."""

    text: str
    # "irregular", "rare", "outdated" and friends; empty for the plain form.
    note: str = ""


@dataclass(frozen=True)
class DictionaryEntry:
    expression: str
    reading: str
    # Every gloss of every sense, flat.
    definitions: tuple[str, ...]
    dictionary: str
    tags: tuple[str, ...] = ()
    score: int = 0
    # Yomitan term-bank index 3: the conjugation class; empty if it doesn't conjugate.
    rules: str = ""
    # Empty without structured content; `definitions` is then the whole entry.
    senses: tuple[Sense, ...] = ()
    forms: tuple[WordForm, ...] = ()
    attribution: str = ""
    # The expression whose content replaced a pointer-only entry, if any.
    redirect: str = ""


@dataclass(frozen=True)
class AlternativeReading:
    """A word the text would spell had the recogniser's runner-up kanji been right."""

    source: str
    probability: float
    entry: DictionaryEntry


@dataclass(frozen=True)
class LookupResult:
    source: str
    matched: str
    consumed: int
    entries: tuple[DictionaryEntry, ...] = field(default_factory=tuple)
    deinflected: bool = False
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def found(self) -> bool:
        return bool(self.entries)


@dataclass(frozen=True)
class DiagnosticItem:
    name: str
    ok: bool
    detail: str
    extra: dict[str, Any] = field(default_factory=dict)
