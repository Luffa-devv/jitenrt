from __future__ import annotations

import html
import math
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

import numpy as np
from PIL import Image

from . import APP_NAME
from .anki import AnkiConnect, AnkiDuplicate, AnkiError, AnkiUnavailable, card_source, make_card
from .capture import CaptureTarget
from .debugging import DebugLog, describe_environment
from .dictionaries import DictionaryDatabase
from .gamename import game_name
from .ink import drop_clipped, drop_redundant, tighten
from .language import JAPANESE, short_name
from .models import AlternativeReading, LookupResult, Sense, TextRegion
from .sentence import Sentence, sentence_at


HOVER_BACKDROP_MODES = ("off", "translucent", "binarized")


def normalize_hover_backdrop(value: str) -> str:
    """Return a supported hover backdrop, falling back to the safe default."""

    return value if value in HOVER_BACKDROP_MODES else "binarized"


def binarized_hover_tile(
    image: Image.Image,
    bounds: tuple[float, float, float, float],
    threshold: int = 180,
    padding: int = 2,
) -> tuple[tuple[int, int, int, int], Image.Image]:
    """Extract hovered text as an opaque white-on-black tile; polarity from the border."""

    left, top, right, bottom = bounds
    left_i = max(0, int(math.floor(left)) - padding)
    top_i = max(0, int(math.floor(top)) - padding)
    right_i = min(image.width, int(math.ceil(right)) + padding)
    bottom_i = min(image.height, int(math.ceil(bottom)) + padding)
    if right_i <= left_i or bottom_i <= top_i:
        raise ValueError("hover bounds do not intersect the image")

    crop = image.crop((left_i, top_i, right_i, bottom_i)).convert("L")
    gray = np.asarray(crop, dtype=np.uint8)
    crop.close()
    border = np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1]))
    background = float(np.median(border))
    cutoff = min(254, max(1, int(threshold)))
    if background < 128:
        foreground = gray >= cutoff
    else:
        foreground = gray <= 255 - cutoff

    # Very low contrast would leave the tile empty: keep the strongest decile.
    if not foreground.any() and int(gray.max()) - int(gray.min()) >= 8:
        if background < 128:
            foreground = gray >= np.percentile(gray, 90)
        else:
            foreground = gray <= np.percentile(gray, 10)
    binary = np.where(foreground, 255, 0).astype(np.uint8)
    tile = Image.fromarray(binary, mode="L").convert("RGB")
    return (left_i, top_i, right_i, bottom_i), tile


def _gtk():
    import gi
    import cairo

    gi.require_foreign("cairo")

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk

    return Gdk, GLib, Gtk


@dataclass(frozen=True)
class ImageTransform:
    scale: float
    offset_x: float
    offset_y: float
    width: float
    height: float

    @classmethod
    def contain(
        cls, image_width: int, image_height: int, widget_width: int, widget_height: int
    ) -> "ImageTransform":
        if image_width <= 0 or image_height <= 0 or widget_width <= 0 or widget_height <= 0:
            return cls(1.0, 0.0, 0.0, float(image_width), float(image_height))
        scale = min(widget_width / image_width, widget_height / image_height)
        width = image_width * scale
        height = image_height * scale
        return cls(scale, (widget_width - width) / 2, (widget_height - height) / 2, width, height)

    def to_image(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.offset_x) / self.scale, (y - self.offset_y) / self.scale

    def to_widget(self, x: float, y: float) -> tuple[float, float]:
        return self.offset_x + x * self.scale, self.offset_y + y * self.scale


@dataclass(frozen=True)
class ImageSelection:
    """A half-open crop rectangle in captured-image pixel coordinates."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.right, self.bottom


@dataclass(frozen=True)
class PopupPlacement:
    x: int
    y: int
    max_height: int


Rectangle = tuple[float, float, float, float]

# Far enough that drifting off a word doesn't land on the popup and keep it open.
POINTER_CLEARANCE = 56


def _overlap_area(first: Rectangle, second: Rectangle) -> float:
    a_left, a_top, a_right, a_bottom = first
    b_left, b_top, b_right, b_bottom = second
    width = min(a_right, b_right) - max(a_left, b_left)
    height = min(a_bottom, b_bottom) - max(a_top, b_top)
    if width <= 0 or height <= 0:
        return 0.0
    return width * height


def popup_placement(
    pointer_x: float,
    pointer_y: float,
    viewport_width: int,
    viewport_height: int,
    popup_width: int,
    natural_height: int,
    *,
    maximum_height: int = 560,
    margin: int = 18,
    avoid: tuple[Rectangle, ...] = (),
    protect: Rectangle | None = None,
) -> PopupPlacement:
    """Place a popup beside the pointer: never over *protect* (the looked-up span)
    or the pointer, then covering the least of *avoid*, then closest."""

    usable_width = max(1, viewport_width)
    usable_height = max(1, viewport_height)
    max_height = max(1, min(maximum_height, usable_height - 2 * margin))
    popup_height = max(1, min(natural_height, max_height))

    highest = max(margin, usable_height - popup_height - margin)
    furthest = max(margin, usable_width - popup_width - margin)

    def clamp(x: float, y: float) -> tuple[float, float]:
        return (
            max(margin, min(x, furthest)),
            max(margin, min(y, highest)),
        )

    right = pointer_x + POINTER_CLEARANCE
    left = pointer_x - popup_width - POINTER_CLEARANCE
    below = pointer_y + POINTER_CLEARANCE
    above = pointer_y - popup_height - POINTER_CLEARANCE

    # Beside the pointer, then against the text's edges, then the corners.
    rows = [below, above, margin, highest]
    for rectangle in avoid:
        rows.append(rectangle[3] + POINTER_CLEARANCE // 2)
        rows.append(rectangle[1] - popup_height - POINTER_CLEARANCE // 2)
    seen: set[int] = set()
    ordered_rows: list[float] = []
    for row in rows:
        key = int(max(margin, min(row, highest)))
        if key not in seen:
            seen.add(key)
            ordered_rows.append(row)
        if len(ordered_rows) >= 24:
            break

    candidates = [clamp(column, row) for row in ordered_rows for column in (right, left)]
    candidates += [
        clamp(margin, margin),
        clamp(furthest, margin),
        clamp(margin, highest),
        clamp(furthest, highest),
    ]

    def score(position: tuple[float, float]) -> tuple[int, int, float, float]:
        x, y = position
        box = (x, y, x + popup_width, y + popup_height)
        covers_protected = (
            1 if protect is not None and _overlap_area(box, protect) > 0 else 0
        )
        # Clamping can slide a card under the pointer, where it would never hide.
        covers_pointer = (
            1 if x <= pointer_x <= x + popup_width and y <= pointer_y <= y + popup_height
            else 0
        )
        covered = sum(_overlap_area(box, rectangle) for rectangle in avoid)
        distance = abs(x - pointer_x) + abs(y - pointer_y)
        return covers_protected, covers_pointer, covered, distance

    # min() keeps the first of equal scores, so candidate order breaks ties.
    chosen_x, chosen_y = min(candidates, key=score)

    # GTK may under-report the height before layout; stay in the viewport anyway.
    chosen_x = max(margin, min(chosen_x, furthest))
    chosen_y = max(margin, min(chosen_y, highest))

    return PopupPlacement(int(chosen_x), int(chosen_y), int(max_height))


def selection_from_widget(
    start: tuple[float, float],
    end: tuple[float, float],
    transform: ImageTransform,
    image_width: int,
    image_height: int,
    minimum_widget_size: float = 12.0,
) -> ImageSelection | None:
    """Convert a drag rectangle to a clamped image crop."""

    if abs(end[0] - start[0]) < minimum_widget_size or abs(end[1] - start[1]) < minimum_widget_size:
        return None
    start_x, start_y = transform.to_image(*start)
    end_x, end_y = transform.to_image(*end)
    left = max(0, min(image_width, math.floor(min(start_x, end_x))))
    top = max(0, min(image_height, math.floor(min(start_y, end_y))))
    right = max(0, min(image_width, math.ceil(max(start_x, end_x))))
    bottom = max(0, min(image_height, math.ceil(max(start_y, end_y))))
    if right <= left or bottom <= top:
        return None
    return ImageSelection(left, top, right, bottom)


def region_at(
    regions: Iterable[TextRegion], x: float, y: float
) -> tuple[int, TextRegion, int] | None:
    for region_index, region in enumerate(regions):
        character = region.character_at(x, y)
        if character is not None:
            return region_index, region, character
    return None


# Separates a sense number from its first gloss.
MARKER_GAP = "  "
# Indent levels: the card's edge; definitions set in from the headword; text
# hanging under a sense number. Text form pads, widget form sets a margin.
FLUSH, SENSE, BODY = 0, 1, 2
# FIGURE SPACE is a digit wide and PUNCTUATION SPACE a period wide, so BODY matches "N.".
INDENT_TEXT = {FLUSH: "", SENSE: "  ", BODY: "  " + "\u2007\u2008" + MARKER_GAP}
# "1." plus MARKER_GAP is 17 px at the default size.
INDENT_PIXELS = {FLUSH: 0, SENSE: 12, BODY: 12 + 17}
# A small blank line, for breathing room rather than a separator.
THIN_GAP = "<span size='xx-small'> </span>"
# About a quarter of a blank line, between the badge row and the first definition.
BADGE_GAP = "<span size='2560'> </span>"


def is_kanji_entry(entry) -> bool:
    """An entry from a kanji dictionary, which gets no card."""

    return any(tag.casefold() == "kanji" for tag in entry.tags)


def sentence_preview(sentence: Sentence, length: int) -> str:
    """The sentence a card would take, small, the looked-up word picked out."""

    start = sentence.start
    end = min(len(sentence.text), start + max(1, length))
    return (
        "<span size='small' foreground='#6b7280'>"
        f"{html.escape(sentence.text[:start])}"
        f"<span foreground='#4f46e5' weight='bold'>{html.escape(sentence.text[start:end])}</span>"
        f"{html.escape(sentence.text[end:])}</span>"
    )


def _alternative_lines(
    alternatives: Sequence[AlternativeReading],
    anchors: list | None = None,
    offset: int = 0,
) -> list[tuple[int, str, str]]:
    """The captioned section offering what a misread character might have been,
    one short entry per candidate."""

    if not alternatives:
        return []
    lines: list[tuple[int, str, str]] = [
        (FLUSH, "", ""),
        (
            FLUSH,
            "",
            "<span size='small' weight='bold' foreground='#b45309'>"
            "If the scan misread a character</span>",
        ),
    ]
    for reading in alternatives:
        entry = reading.entry
        lines.append((FLUSH, "", THIN_GAP))
        heading = (
            f"<span size='large' foreground='#111827' weight='bold'>"
            f"{html.escape(reading.source)}</span>"
        )
        if entry.reading and entry.reading != entry.expression:
            heading += (
                f"  <span foreground='#0f766e'>{html.escape(entry.reading)}</span>"
            )
        heading += (
            f"  <span size='small' foreground='#9ca3af'>"
            f"{reading.probability:.0%}</span>"
        )
        if anchors is not None and not is_kanji_entry(entry):
            anchors.append((offset + len(lines), reading))
        lines.append((FLUSH, "", heading))
        senses = entry.senses or (Sense(glosses=entry.definitions),)
        glosses = [
            html.escape(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", gloss)).strip())
            for gloss in senses[0].glosses[:3]
            if gloss.strip()
        ]
        if glosses:
            lines.append(
                (FLUSH, "", f"<span foreground='#374151'>{'; '.join(glosses)}</span>")
            )
    return lines


def popup_lines(
    result: LookupResult,
    alternatives: Sequence[AlternativeReading] = (),
    anchors: list | None = None,
) -> tuple[tuple[int, str, str], ...]:
    """Split the popup into (indent level, sense marker, content) lines. Given a
    list as `anchors`, appends (line index, entry) for each line that gets a +."""

    if not result.entries:
        head = [
            (
                FLUSH,
                "",
                f"<span size='xx-large' foreground='#111827' weight='bold'>"
                f"{html.escape(result.source)}</span>",
            ),
            (FLUSH, "", "<span foreground='#6b7280'>No dictionary match</span>"),
        ]
        return (*head, *_alternative_lines(alternatives, anchors, len(head)))

    def badge(text: str, background: str, foreground: str = "#ffffff") -> str:
        # Non-breaking spaces: a wrapped badge would look like two tags.
        label = html.escape(text).replace(" ", " ")
        return (
            f"<span size='small' weight='bold' background='{background}' "
            f"foreground='{foreground}'> {label} </span>"
        )

    def example_markup(example) -> str:
        """Colour the word the sentence illustrates, when the dictionary marks it."""

        japanese = example.japanese
        if not example.keyword or example.keyword not in japanese:
            return html.escape(japanese)
        head, _, tail = japanese.partition(example.keyword)
        return (
            f"{html.escape(head)}"
            f"<span foreground='#0f766e' weight='bold'>"
            f"{html.escape(example.keyword)}</span>"
            f"{html.escape(tail)}"
        )

    def definition_text(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value)
        normalized = re.sub(r"[ \t]+", " ", normalized).strip()
        lines = [line.strip() for line in normalized.splitlines() if line.strip()]
        return "\n      ".join(html.escape(line) for line in lines)

    lines: list[tuple[int, str, str]] = []

    def emit(level: int, markup: str = "", marker: str = "") -> None:
        lines.append((level, marker, markup))

    if result.deinflected:
        reason = " → ".join(result.reasons)
        emit(
            FLUSH,
            f"<span foreground='#6b7280' size='small'>Inflected form: "
            f"<b>{html.escape(result.source)}</b> → {html.escape(result.matched)}"
            f"  ·  {html.escape(reason)}</span>",
        )

    seen: set[tuple[object, ...]] = set()
    current_headword: tuple[str, str] | None = None
    rendered_entries = 0
    for entry in result.entries:
        key = (
            entry.expression,
            entry.reading,
            entry.dictionary,
            entry.tags,
            entry.definitions,
            entry.senses,
        )
        if key in seen:
            continue
        seen.add(key)
        rendered_entries += 1
        if rendered_entries > 8:
            break

        # Entries sharing a headword share a heading; a redirect gets its own.
        headword = (entry.expression, entry.reading, entry.redirect)
        if headword != current_headword:
            if lines:
                emit(FLUSH)
            if entry.reading and entry.reading != entry.expression:
                emit(
                    FLUSH,
                    f"<span size='medium' foreground='#0f766e'>"
                    f"{html.escape(entry.reading)}</span>",
                )
            emit(
                FLUSH,
                f"<span size='xx-large' foreground='#111827' weight='bold'>"
                f"{html.escape(entry.expression)}</span>",
            )
            emit(FLUSH, THIN_GAP)
            current_headword = headword

        display_tags = tuple(dict.fromkeys(tag for tag in entry.tags if tag))
        metadata = [badge(entry.dictionary, "#7c3aed")]
        metadata.extend(badge(tag, "#e5e7eb", "#374151") for tag in display_tags[:8])
        if anchors is not None and not is_kanji_entry(entry):
            anchors.append((len(lines), entry))
        emit(FLUSH, "  ".join(metadata))
        if entry.redirect:
            # Say where the borrowed meanings came from.
            emit(
                FLUSH,
                f"<span size='small' foreground='#6b7280'>⟶ </span>"
                f"<span size='small' foreground='#0f766e'>"
                f"{html.escape(entry.redirect)}</span>",
            )
        emit(FLUSH, BADGE_GAP)

        # Without structured content, the definitions are one unnumbered sense.
        senses = entry.senses or (Sense(glosses=entry.definitions),)
        numbered = len(senses) > 1
        for index, sense in enumerate(senses, 1):
            glosses = tuple(
                formatted
                for gloss in sense.glosses[:8]
                if (formatted := definition_text(gloss))
            )
            if not glosses and not sense.examples and not sense.notes:
                continue
            if index > 1 and lines and lines[-1][2]:
                emit(FLUSH)
            compact = (
                0 < len(glosses) <= 3
                and sum(len(gloss) for gloss in glosses) <= 120
            )
            # A lone sense gets bullets, unless it is short enough for one line,
            # which then sits flush with the headword.
            bulleted = not numbered and not compact
            body_level = FLUSH if (not numbered and compact) else BODY
            if glosses:
                if compact:
                    emit(
                        BODY if numbered else FLUSH,
                        f"<span foreground='#374151'>{'; '.join(glosses)}</span>",
                        f"<span foreground='#9ca3af'>{index}.</span>" if numbered else "",
                    )
                else:
                    for position, gloss in enumerate(glosses):
                        if position == 0 and numbered:
                            marker = f"<span foreground='#9ca3af'>{index}.</span>"
                        elif bulleted:
                            marker = "<span foreground='#9ca3af'>\u2022</span>"
                        else:
                            marker = ""
                        emit(
                            BODY,
                            f"<span foreground='#374151'>{gloss}</span>",
                            marker,
                        )
            for note in sense.notes[:2]:
                emit(
                    body_level,
                    f"<span size='small' foreground='#6b7280'>"
                    f"{html.escape(note)}</span>",
                )
            if sense.examples:
                # Under a caption, so a sentence isn't read as a gloss.
                emit(FLUSH, THIN_GAP)
                emit(
                    FLUSH if bulleted else body_level,
                    "<span size='small' weight='bold' foreground='#4f46e5'>"
                    "Example</span>",
                )
            # Under a flush caption, contents go one step in, as under Forms.
            example_level = SENSE if bulleted else body_level
            for example in sense.examples[:2]:
                emit(
                    example_level,
                    f"<span foreground='#374151'>{example_markup(example)}</span>",
                )
                if example.english:
                    emit(
                        example_level,
                        f"<span size='small' style='italic' foreground='#6b7280'>"
                        f"{html.escape(example.english)}</span>",
                    )
            for reference in sense.references[:2]:
                emit(
                    example_level,
                    f"<span size='small' foreground='#6b7280'>"
                    f"{html.escape(reference)}</span>",
                )

        if entry.forms:
            emit(FLUSH)
            emit(
                FLUSH,
                "<span size='small' weight='bold' foreground='#4f46e5'>Forms</span>",
            )
            rendered_forms = [
                html.escape(form.text)
                + (
                    f" <span size='small' foreground='#9ca3af'>"
                    f"({html.escape(form.note)})</span>"
                    if form.note
                    else ""
                )
                for form in entry.forms[:10]
            ]
            emit(
                SENSE,
                f"<span foreground='#374151'>"
                f"{'  \u00b7  '.join(rendered_forms)}</span>",
            )

        if entry.attribution:
            emit(FLUSH)
            emit(
                FLUSH,
                f"<span size='x-small' foreground='#6b7280'>"
                f"Source: {html.escape(entry.attribution)}</span>",
            )
        emit(FLUSH)
    while lines and not lines[-1][2]:
        lines.pop()
    lines.extend(_alternative_lines(alternatives, anchors, len(lines)))
    return tuple(lines)


def format_lookup(result: LookupResult) -> str:
    """The popup as one Pango markup string, indents rendered as padding."""

    return "\n".join(
        _line_text(level, marker, markup)
        for level, marker, markup in popup_lines(result)
    )


def _line_text(level: int, marker: str, markup: str) -> str:
    if not markup:
        return ""
    if marker:
        # The marker sits in the hang, so the padding shrinks to make room.
        return INDENT_TEXT[SENSE] + marker + MARKER_GAP + markup
    return INDENT_TEXT[level] + markup


def clear_popup_body(column) -> None:
    """Drop every line widget. Needs no toolkit, so disposal can always run."""

    child = column.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        column.remove(child)
        child = following


def fill_popup_body(
    Gtk,
    column,
    lines: tuple[tuple[int, str, str], ...],
    actions: dict | None = None,
) -> None:
    """Lay the popup out as one wrapping label per line, indented by margins so
    wrapped lines hang. `actions` maps a line index to a widget at its end."""

    def text_label(markup: str):
        label = Gtk.Label()
        label.set_use_markup(True)
        label.set_wrap(True)
        label.set_wrap_mode(2)
        label.set_xalign(0)
        label.set_yalign(0)
        label.set_selectable(True)
        # Selectable labels grab focus and render every glyph highlighted.
        label.set_can_focus(False)
        label.set_markup(markup or " ")
        label.select_region(0, 0)
        label.add_css_class("dictionary-popup-text")
        return label

    clear_popup_body(column)
    hang = INDENT_PIXELS[BODY] - INDENT_PIXELS[SENSE]
    for index, (level, marker, markup) in enumerate(lines):
        content = text_label(markup)
        content.set_hexpand(True)
        action = (actions or {}).get(index)
        if action is not None:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_margin_start(INDENT_PIXELS.get(level, 0))
            action.set_valign(Gtk.Align.CENTER)
            row.append(content)
            row.append(action)
            column.append(row)
            continue
        if not marker:
            content.set_margin_start(INDENT_PIXELS.get(level, 0))
            column.append(content)
            continue
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        row.set_margin_start(INDENT_PIXELS[SENSE])
        number = text_label(marker)
        number.set_wrap(False)
        number.set_size_request(hang, -1)
        number.set_valign(Gtk.Align.START)
        row.append(number)
        row.append(content)
        column.append(row)


class ScanOverlay:
    """Snapshot region selector followed by a frozen hover overlay. In "peek"
    mode (live mode) the whole frame is read at once, with no selection step."""

    def __init__(
        self,
        application,
        image: Image.Image,
        dictionaries: DictionaryDatabase,
        on_selection: Callable[["ScanOverlay", ImageSelection], None],
        on_close: Callable[["ScanOverlay"], None] | None = None,
        selection_mode: str = "ask",
        capture_target: CaptureTarget | None = None,
        hover_backdrop: str = "binarized",
        popup_hide_delay_ms: int = 220,
        debug: DebugLog | None = None,
        alternative_readings: int = 5,
        on_pointer: Callable[[float, float], None] | None = None,
        instructions: str | None = None,
        anki: dict | None = None,
    ):
        Gdk, GLib, Gtk = _gtk()
        # Anki settings once `anki-setup` has run: each entry then gets a +.
        self.anki = anki
        # No card before every line is in: a sentence may continue on one still being read.
        self._recognised = False
        self._anki_buttons: list = []
        # Gets the pointer's captured-image position, so its line is read first.
        self.on_pointer = on_pointer
        # In widget space, to refresh the hover when regions arrive under a still pointer.
        self._last_pointer: tuple[float, float] | None = None
        self.Gdk, self.GLib, self.Gtk = Gdk, GLib, Gtk
        self.image = image.convert("RGB")
        self.dictionaries = dictionaries
        # Names the language in hints; the dictionaries belong to the selected one.
        self.text_language = short_name(getattr(dictionaries, "language", JAPANESE))
        self.on_selection: Callable[["ScanOverlay", ImageSelection], None] | None = on_selection
        self.on_close = on_close
        self.selection_mode = (
            selection_mode if selection_mode in ("ask", "region", "full", "peek") else "ask"
        )
        self.capture_target = capture_target
        self.hover_backdrop = normalize_hover_backdrop(hover_backdrop)
        self.popup_hide_delay_ms = max(0, min(10_000, int(popup_hide_delay_ms)))
        self.alternative_readings = max(0, int(alternative_readings))
        self.debug = debug or DebugLog()
        self.mode = "select"
        self.selection: ImageSelection | None = None
        self.regions: tuple[TextRegion, ...] = ()
        self.highlight: tuple[TextRegion, int, int] | None = None
        self._hover_key: tuple[int, int] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._drag_end: tuple[float, float] | None = None
        self._close_notified = False
        self._hint_timeout_id: int | None = None
        self._popup_hide_timeout_id: int | None = None
        self._popup_settle_id: int | None = None
        self._popup_hovered = False
        # A clicked word's popup stays put while the pointer crosses other text.
        self._locked = False
        self._hover_backdrop_bounds: tuple[int, int, int, int] | None = None
        self._hover_backdrop_data: bytearray | None = None
        self._hover_backdrop_surface = None

        self.window = Gtk.ApplicationWindow(application=application)
        self.window.set_title(f"{APP_NAME} scan")
        self.window.set_decorated(False)
        # Destroyed, never hidden, or each scan would keep its screenshot texture.
        self.window.set_hide_on_close(False)
        self.window.add_css_class("scan-overlay-window")
        self.window.connect("close-request", self._close_request)

        self.root = Gtk.Overlay()
        self.root.add_css_class("scan-overlay-root")
        self.window.set_child(self.root)
        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_can_shrink(True)
        self.picture.set_paintable(self._texture(self.image))
        self.root.set_child(self.picture)

        self.canvas = Gtk.DrawingArea()
        self.canvas.add_css_class("scan-overlay-canvas")
        self.canvas.set_hexpand(True)
        self.canvas.set_vexpand(True)
        self.canvas.set_draw_func(self._draw)
        self.canvas.set_cursor_from_name("progress" if self.peek else "crosshair")
        self.root.add_overlay(self.canvas)

        self.spinner = Gtk.Spinner(spinning=False)
        if self.peek:
            self.spinner.set_halign(Gtk.Align.END)
            self.spinner.set_valign(Gtk.Align.START)
            self.spinner.set_margin_top(24)
            self.spinner.set_margin_end(24)
        else:
            self.spinner.set_halign(Gtk.Align.CENTER)
            self.spinner.set_valign(Gtk.Align.CENTER)
        self.spinner.add_css_class("scan-spinner")
        self.spinner.set_visible(False)
        self.root.add_overlay(self.spinner)

        if self.peek:
            hint = ""
        elif instructions:
            hint = instructions
        elif self.selection_mode == "region":
            hint = "Drag around the game, document, or text to scan   ·   Esc cancels"
        else:
            hint = "Drag around the game, document, or text to scan   ·   Enter selects the whole monitor   ·   Esc cancels"
        self.hint = Gtk.Label(label=hint)
        self.hint.add_css_class("scan-hint")
        self.hint.set_halign(Gtk.Align.CENTER)
        self.hint.set_valign(Gtk.Align.START)
        self.hint.set_margin_top(24)
        self.hint.set_visible(not self.peek)
        self.root.add_overlay(self.hint)

        self.popup_width = 480
        self.popup = Gtk.Frame()
        self.popup.add_css_class("dictionary-popup")
        self.popup.set_size_request(self.popup_width, -1)
        self.popup.set_halign(Gtk.Align.START)
        self.popup.set_valign(Gtk.Align.START)
        self.popup_scroll = Gtk.ScrolledWindow()
        self.popup_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.popup_scroll.set_overlay_scrolling(False)
        self.popup_scroll.set_max_content_height(560)
        self.popup_scroll.set_propagate_natural_height(True)
        # One label per line (see fill_popup_body), rebuilt on every lookup.
        self.popup_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.popup_body.set_margin_top(4)
        self.popup_body.set_margin_bottom(16)
        self.popup_body.set_margin_start(16)
        self.popup_body.set_margin_end(16)
        self.popup_scroll.set_child(self.popup_body)
        # In its own row, so it covers neither the first line nor the scrollbar.
        self.lock_icon = Gtk.DrawingArea()
        self.lock_icon.set_content_width(14)
        self.lock_icon.set_content_height(16)
        self.lock_icon.set_halign(Gtk.Align.END)
        self.lock_icon.set_margin_top(6)
        self.lock_icon.set_margin_end(8)
        self.lock_icon.set_draw_func(self._draw_lock)
        self.lock_icon.set_cursor_from_name("pointer")
        lock_click = Gtk.GestureClick()
        lock_click.connect("pressed", self._lock_clicked)
        self.lock_icon.add_controller(lock_click)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.append(self.lock_icon)
        card.append(self.popup_scroll)
        self.popup.set_child(card)
        self._show_lock_state()
        self.popup.set_visible(False)
        self.root.add_overlay(self.popup)

        # Entering the popup cancels the hide that leaving the text started.
        popup_motion = Gtk.EventControllerMotion()
        popup_motion.connect("enter", self._popup_enter)
        popup_motion.connect("leave", self._popup_leave)
        self.popup.add_controller(popup_motion)

        # Capture phase, so the fullscreen canvas doesn't take the scroll.
        popup_scroll_controller = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
        )
        popup_scroll_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        popup_scroll_controller.connect("scroll", self._popup_scroll)
        self.popup.add_controller(popup_scroll_controller)

        motion = Gtk.EventControllerMotion()
        # Opening under a resting pointer sends "enter", not "motion".
        motion.connect("enter", self._pointer_entered)
        motion.connect("motion", self._motion)
        motion.connect("leave", self._leave)
        self.canvas.add_controller(motion)

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        drag.connect("drag-end", self._drag_finish)
        self.canvas.add_controller(drag)

        click = Gtk.GestureClick()
        click.connect("pressed", self._click)
        self.canvas.add_controller(click)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._key_pressed)
        self.window.add_controller(key)

    @property
    def peek(self) -> bool:
        return self.selection_mode == "peek"

    def _texture(self, image: Image.Image):
        Gdk, GLib = self.Gdk, self.GLib
        payload = GLib.Bytes.new(image.tobytes())
        return Gdk.MemoryTexture.new(
            image.width,
            image.height,
            Gdk.MemoryFormat.R8G8B8,
            payload,
            image.width * 3,
        )

    def show(self) -> None:
        monitor = self._captured_monitor()
        if monitor is not None:
            self.window.fullscreen_on_monitor(monitor)
        else:
            self.window.fullscreen()
        self.window.present()
        if self.selection_mode in ("full", "peek"):
            self.GLib.idle_add(self._accept_full_image)

    def _captured_monitor(self):
        if self.capture_target is None:
            return None
        display = self.window.get_display()
        monitors = display.get_monitors()
        geometry_match = None
        for index in range(monitors.get_n_items()):
            monitor = monitors.get_item(index)
            if monitor is None:
                continue
            connector = monitor.get_connector() or ""
            if connector == self.capture_target.name:
                return monitor
            geometry = monitor.get_geometry()
            if (
                geometry.x == self.capture_target.x
                and geometry.y == self.capture_target.y
                and geometry.width == self.capture_target.width
                and geometry.height == self.capture_target.height
            ):
                geometry_match = monitor
        return geometry_match

    def _accept_full_image(self) -> bool:
        self._accept_selection(ImageSelection(0, 0, self.image.width, self.image.height))
        return False

    def close(self) -> None:
        if self.mode == "closed":
            return
        self._dispose()
        self.window.destroy()

    def log_geometry(self) -> str:
        """Describe how captured pixels map onto the window, for the debug log."""

        transform = self._transform()
        return (
            f"image {self.image.width}x{self.image.height}  "
            f"window {self.window.get_width()}x{self.window.get_height()}  "
            f"canvas {self.canvas.get_width()}x{self.canvas.get_height()}  "
            f"scale {transform.scale:.4f}  "
            f"offset {transform.offset_x:.1f},{transform.offset_y:.1f}"
        )

    def update_regions(self, regions: tuple[TextRegion, ...], final: bool = True) -> None:
        """Show recognised regions; `final=False` for a peek's lines so far. The
        hovered region is found again by value, as its index can move."""

        if self.mode == "closed":
            return
        raw_count = len(regions)
        # Geometry only: the recognised text stays as the engine returned it.
        regions = drop_clipped(
            self.image, drop_redundant(tighten(self.image, regions))
        )
        if self.debug.enabled() and final:
            self.debug.write(f"geometry: {self.log_geometry()}")
            self.debug.write(f"session: {describe_environment()}")
            dropped = raw_count - len(regions)
            suffix = f" ({dropped} redundant dropped)" if dropped else ""
            self.debug.write(f"regions: {len(regions)} recognised{suffix}")
            for index, region in enumerate(regions[:12]):
                bounds = tuple(round(value) for value in region.bounds)
                text_bounds = tuple(round(value) for value in region.text_bounds)
                trimmed = "" if text_bounds == bounds else f" ink-bounds={text_bounds}"
                # Tells a mis-measured edge from a dropped character; absolute x.
                if region.character_edges is None:
                    edges = " edges=even"
                else:
                    origin = text_bounds[1] if region.vertical else text_bounds[0]
                    placed = ",".join(
                        str(round(origin + edge)) for edge in region.character_edges[:40]
                    )
                    edges = f" edges=[{placed}]"
                self.debug.write(
                    f"  region {index} image-bounds={bounds}{trimmed}"
                    f"{edges} {region.text!r}"
                )
        hovered = self.highlight[0] if self.highlight else None
        self.mode = "hover"
        self.regions = regions
        if self._hover_key is not None:
            if hovered is not None and hovered in regions:
                self._hover_key = (regions.index(hovered), self._hover_key[1])
            else:
                self._hover_key = None
        if final:
            self.spinner.stop()
            self.spinner.set_visible(False)
            self._recognised = True
            if self.anki is not None:
                # The sentence may have gained a line: refresh unless locked.
                if not self._locked:
                    self._hover_key = None
                for button in self._anki_buttons:
                    if button.get_label() == "+":
                        button.set_sensitive(True)
                        button.set_tooltip_text("Add to Anki")
        self.canvas.set_cursor_from_name("default")
        if self._last_pointer is not None:
            # Look up under a resting pointer without waiting for it to move.
            self._motion(None, *self._last_pointer)
        if self.peek:
            # A peek shows a hint only when nothing was found.
            if final and not regions:
                self.hint.set_text(f"No {self.text_language} text found")
                self.hint.set_visible(True)
        elif regions:
            self.hint.set_text(
                f"{len(regions)} {self.text_language} text region{'s' if len(regions) != 1 else ''} found   ·   Hover text   ·   Click outside or press Esc to return"
            )
            if self._hint_timeout_id is not None:
                self.GLib.source_remove(self._hint_timeout_id)
            self._hint_timeout_id = self.GLib.timeout_add(2800, self._hide_ready_hint)
        else:
            self.hint.set_text(f"No {self.text_language} text found in that region   ·   Click or press Esc to return")
        self.canvas.queue_draw()

    def show_error(self, message: str) -> None:
        if self.mode == "closed":
            return
        self.mode = "hover"
        self.spinner.stop()
        self.spinner.set_visible(False)
        self.canvas.set_cursor_from_name("default")
        if self.peek:
            self.hint.set_text(message)
            self.hint.set_visible(True)
        else:
            self.hint.set_text(message + "   ·   Click or press Esc to return")

    def _transform(self) -> ImageTransform:
        return ImageTransform.contain(
            self.image.width,
            self.image.height,
            self.canvas.get_width(),
            self.canvas.get_height(),
        )

    def _draw(self, _area, context, width: int, height: int) -> None:
        transform = ImageTransform.contain(self.image.width, self.image.height, width, height)
        if self.mode == "select":
            self._draw_selection(context, transform)
            return
        if self.mode not in ("ocr", "hover"):
            return
        context.set_line_width(1.5)
        context.set_source_rgba(0.25, 0.78, 0.94, 0.55)
        for region in self.regions:
            left, top, right, bottom = region.text_bounds
            x1, y1 = transform.to_widget(left, top)
            x2, y2 = transform.to_widget(right, bottom)
            context.rectangle(x1, y1, x2 - x1, y2 - y1)
            context.stroke()
        if self.highlight:
            region, start, length = self.highlight
            left, top, right, bottom = region.span_bounds(start, length)
            if (
                self.hover_backdrop == "binarized"
                and self._hover_backdrop_bounds is not None
                and self._hover_backdrop_surface is not None
            ):
                tile_left, tile_top, tile_right, tile_bottom = self._hover_backdrop_bounds
                tile_x1, tile_y1 = transform.to_widget(tile_left, tile_top)
                tile_x2, tile_y2 = transform.to_widget(tile_right, tile_bottom)
                surface = self._hover_backdrop_surface
                context.save()
                context.translate(tile_x1, tile_y1)
                context.scale(
                    (tile_x2 - tile_x1) / max(1, surface.get_width()),
                    (tile_y2 - tile_y1) / max(1, surface.get_height()),
                )
                context.set_source_surface(surface, 0, 0)
                context.paint()
                context.restore()
                x1, y1, x2, y2 = tile_x1, tile_y1, tile_x2, tile_y2
            else:
                x1, y1 = transform.to_widget(left, top)
                x2, y2 = transform.to_widget(right, bottom)
                if self.hover_backdrop == "translucent":
                    context.set_source_rgba(0.0, 0.0, 0.0, 0.72)
                else:
                    # "off" keeps a translucent tint, so the span stays visible.
                    context.set_source_rgba(0.96, 0.76, 0.20, 0.35)
                context.rectangle(x1, y1, x2 - x1, y2 - y1)
                context.fill()
            context.set_source_rgba(1.0, 0.82, 0.28, 0.95)
            context.rectangle(x1, y1, x2 - x1, y2 - y1)
            context.set_line_width(2.5)
            context.stroke()

    def _prepare_hover_backdrop(
        self, region: TextRegion, start: int, length: int
    ) -> None:
        self._clear_hover_backdrop()
        if self.hover_backdrop != "binarized":
            return
        tile = None
        try:
            import cairo

            bounds, tile = binarized_hover_tile(
                self.image,
                region.span_bounds(start, length),
            )
            width, height = tile.size
            grayscale = tile.convert("L")
            luminance = np.asarray(grayscale, dtype=np.uint8)
            pixels = np.empty((height, width, 4), dtype=np.uint8)
            pixels[:, :, 0] = luminance
            pixels[:, :, 1] = luminance
            pixels[:, :, 2] = luminance
            pixels[:, :, 3] = 255
            data = bytearray(pixels.tobytes())
            surface = cairo.ImageSurface.create_for_data(
                data,
                cairo.FORMAT_ARGB32,
                width,
                height,
                width * 4,
            )
            grayscale.close()
        except (ImportError, OSError, TypeError, ValueError):
            return
        finally:
            if tile is not None:
                tile.close()
        self._hover_backdrop_bounds = bounds
        self._hover_backdrop_data = data
        self._hover_backdrop_surface = surface

    def _clear_hover_backdrop(self) -> None:
        self._hover_backdrop_surface = None
        self._hover_backdrop_data = None
        self._hover_backdrop_bounds = None

    def _draw_selection(self, context, transform: ImageTransform) -> None:
        image_x1 = transform.offset_x
        image_y1 = transform.offset_y
        image_x2 = image_x1 + transform.width
        image_y2 = image_y1 + transform.height
        selection = self._selection_widget_bounds(transform)
        context.set_source_rgba(0.02, 0.03, 0.05, 0.42)
        if selection is None:
            context.rectangle(image_x1, image_y1, transform.width, transform.height)
            context.fill()
            return
        left, top, right, bottom = selection
        context.rectangle(image_x1, image_y1, transform.width, max(0, top - image_y1))
        context.rectangle(image_x1, bottom, transform.width, max(0, image_y2 - bottom))
        context.rectangle(image_x1, top, max(0, left - image_x1), max(0, bottom - top))
        context.rectangle(right, top, max(0, image_x2 - right), max(0, bottom - top))
        context.fill()
        context.set_source_rgba(0.25, 0.82, 1.0, 0.98)
        context.set_line_width(2.0)
        context.rectangle(left, top, right - left, bottom - top)
        context.stroke()

    def _selection_widget_bounds(
        self, transform: ImageTransform
    ) -> tuple[float, float, float, float] | None:
        if self._drag_start is None or self._drag_end is None:
            return None
        image_left = transform.offset_x
        image_top = transform.offset_y
        image_right = image_left + transform.width
        image_bottom = image_top + transform.height
        left = max(image_left, min(image_right, min(self._drag_start[0], self._drag_end[0])))
        top = max(image_top, min(image_bottom, min(self._drag_start[1], self._drag_end[1])))
        right = max(image_left, min(image_right, max(self._drag_start[0], self._drag_end[0])))
        bottom = max(image_top, min(image_bottom, max(self._drag_start[1], self._drag_end[1])))
        return left, top, right, bottom

    def _drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        if self.mode != "select":
            return
        self._drag_start = (start_x, start_y)
        self._drag_end = self._drag_start
        self.canvas.queue_draw()

    def _drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self.mode != "select" or self._drag_start is None:
            return
        self._drag_end = (self._drag_start[0] + offset_x, self._drag_start[1] + offset_y)
        self.canvas.queue_draw()

    def _drag_finish(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self.mode != "select" or self._drag_start is None:
            return
        self._drag_end = (self._drag_start[0] + offset_x, self._drag_start[1] + offset_y)
        selection = selection_from_widget(
            self._drag_start,
            self._drag_end,
            self._transform(),
            self.image.width,
            self.image.height,
        )
        if self.debug.enabled():
            self.debug.write(
                f"drag: start widget={self._drag_start} end widget={self._drag_end} "
                f"gesture offset=({offset_x:.0f},{offset_y:.0f}) "
                f"selection={selection.box if selection else None}"
            )
        if selection is None:
            self._drag_start = None
            self._drag_end = None
            self.hint.set_text("Selection is too small—drag a larger rectangle   ·   Esc cancels")
            self.canvas.queue_draw()
            return
        self._accept_selection(selection)

    def _accept_selection(self, selection: ImageSelection) -> None:
        if self.mode != "select":
            return
        self.mode = "ocr"
        self.selection = selection
        # Keep the frozen frame: a transparent fullscreen window may be composited
        # as opaque (black), and the snapshot keeps OCR geometry aligned.
        self.picture.set_visible(True)
        self.spinner.set_visible(True)
        self.spinner.start()
        if self.peek:
            self.canvas.set_cursor_from_name("progress")
        else:
            self.hint.set_text(f"Recognizing {self.text_language} locally…   ·   Esc cancels")
            self.canvas.set_cursor_from_name("wait")
        self.canvas.queue_draw()
        callback = self.on_selection
        self.on_selection = None
        if callback:
            callback(self, selection)

    def _pointer_entered(self, controller, x: float, y: float) -> None:
        self._motion(controller, x, y)

    def _motion(self, _controller, x: float, y: float) -> None:
        self._last_pointer = (x, y)
        transform = self._transform()
        image_x, image_y = transform.to_image(x, y)
        if self.on_pointer is not None:
            self.on_pointer(image_x, image_y)
        if self.mode != "hover" or self._locked:
            return
        hit = region_at(self.regions, image_x, image_y)
        if hit is None:
            # No cancel first: the delay counts from leaving the text, not from the last move.
            self._schedule_popup_hide()
            return
        self._cancel_popup_hide()
        region_index, region, character = hit
        key = (region_index, character)
        if key == self._hover_key:
            return
        self._hover_key = key
        if self.debug.enabled():
            # Once per hovered character: shows any pointer/highlight offset.
            self.debug.write(
                f"hover: pointer widget=({x:.0f},{y:.0f}) "
                f"image=({image_x:.0f},{image_y:.0f}) "
                f"region={tuple(round(v) for v in region.text_bounds)} "
                f"char={character} of {len(region.text)}"
            )
        result = self.dictionaries.lookup(region.text, character)
        consumed = max(1, result.consumed)
        self.highlight = (region, character, consumed)
        alternatives: tuple[AlternativeReading, ...] = ()
        if self.alternative_readings and region.alternatives is not None:
            alternatives = self.dictionaries.alternative_readings(
                region.text,
                character,
                region.alternatives,
                result,
                self.alternative_readings,
            )
        if self.debug.enabled():
            # The highlighted span against the text it claims to cover.
            span = tuple(round(value) for value in region.span_bounds(character, consumed))
            offered = (
                " alternatives="
                + ",".join(
                    f"{reading.source}:{reading.probability:.2f}" for reading in alternatives
                )
                if alternatives
                else ""
            )
            self.debug.write(
                f"  lookup: {region.text[character : character + consumed]!r} "
                f"consumed={consumed} span={span}{offered}"
            )
        self._prepare_hover_backdrop(region, character, consumed)
        if self.anki is None:
            self._set_popup_content(popup_lines(result, alternatives))
        else:
            self._set_card_content(result, alternatives, region_index, region, character, consumed)
        adjustment = self.popup_scroll.get_vadjustment()
        adjustment.set_value(adjustment.get_lower())
        # Visible before placing: GTK measures a hidden widget as zero high.
        self.popup.set_visible(True)
        self._position_popup(x, y)
        self._schedule_popup_settle(x, y)
        self.canvas.queue_draw()

    def _position_popup(self, x: float, y: float, settled: bool = False) -> None:
        width = max(1, self.canvas.get_width())
        height = max(1, self.canvas.get_height())
        maximum_height = max(1, min(560, height - 36))
        # The lock's row is part of the card, so the lines get the rest.
        lock_row = self.lock_icon.get_margin_top() + self.lock_icon.get_content_height()
        self.popup_scroll.set_max_content_height(max(1, maximum_height - lock_row))
        # get_height() lags new content by a frame; measure() until settled.
        popup_height = self.popup.get_height() if settled else 0
        if popup_height <= 1:
            _minimum, natural, _minimum_baseline, _natural_baseline = self.popup.measure(
                self.Gtk.Orientation.VERTICAL,
                self.popup_width,
            )
            popup_height = natural
        avoid, protect = self._text_rectangles()
        placement = popup_placement(
            x,
            y,
            width,
            height,
            self.popup_width,
            max(1, popup_height),
            maximum_height=maximum_height,
            avoid=avoid,
            protect=protect,
        )
        self.popup.set_margin_start(placement.x)
        self.popup.set_margin_top(placement.y)

    def _text_rectangles(self) -> tuple[tuple[Rectangle, ...], Rectangle | None]:
        """Recognised text in widget coordinates, and the hovered span."""

        transform = self._transform()

        def to_widget(bounds: Rectangle) -> Rectangle:
            left, top, right, bottom = bounds
            start_x, start_y = transform.to_widget(left, top)
            end_x, end_y = transform.to_widget(right, bottom)
            return start_x, start_y, end_x, end_y

        avoid = tuple(to_widget(region.text_bounds) for region in self.regions)
        protect: Rectangle | None = None
        if self.highlight is not None:
            region, start, length = self.highlight
            protect = to_widget(region.span_bounds(start, length))
        return avoid, protect

    def _schedule_popup_settle(self, x: float, y: float) -> None:
        """Re-place the popup once its real height is known."""

        if self._popup_settle_id is not None:
            self.GLib.source_remove(self._popup_settle_id)
        self._popup_settle_id = self.GLib.idle_add(self._settle_popup, x, y)

    def _settle_popup(self, x: float, y: float) -> bool:
        self._popup_settle_id = None
        if self.mode == "hover" and self.popup.get_visible():
            self._position_popup(x, y, settled=True)
        return False

    def _leave(self, _controller) -> None:
        self._schedule_popup_hide()

    def _popup_enter(self, _controller, _x: float, _y: float) -> None:
        self._popup_hovered = True
        self._cancel_popup_hide()

    def _popup_leave(self, _controller) -> None:
        self._popup_hovered = False
        self._schedule_popup_hide()

    def _popup_scroll(self, _controller, _dx: float, dy: float) -> bool:
        if not self.popup.get_visible() or dy == 0:
            return False
        adjustment = self.popup_scroll.get_vadjustment()
        lower = adjustment.get_lower()
        upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
        increment = max(44.0, adjustment.get_step_increment())
        current = adjustment.get_value()
        target = min(upper, max(lower, current + dy * increment))
        if math.isclose(current, target, abs_tol=0.1):
            return False
        adjustment.set_value(target)
        return True

    def _schedule_popup_hide(self) -> None:
        if self._locked or self._popup_hovered or not self.popup.get_visible():
            return
        if self._popup_hide_timeout_id is None:
            self._popup_hide_timeout_id = self.GLib.timeout_add(
                self.popup_hide_delay_ms, self._finish_popup_hide
            )

    def _cancel_popup_hide(self) -> None:
        if self._popup_hide_timeout_id is not None:
            self.GLib.source_remove(self._popup_hide_timeout_id)
            self._popup_hide_timeout_id = None

    def _set_popup_content(self, lines: tuple[tuple[int, str], ...]) -> None:
        self._anki_buttons = []
        fill_popup_body(self.Gtk, self.popup_body, lines)

    def _set_card_content(self, result, alternatives, region_index, region, character, consumed) -> None:
        """The popup with the sentence a card would take, and a + per entry."""

        anchors: list = []
        lines = popup_lines(result, alternatives, anchors)
        found = sentence_at(self.regions, region_index, character)
        preview: tuple = ()
        if found is not None:
            preview = ((FLUSH, "", sentence_preview(found, consumed)), (FLUSH, "", THIN_GAP))
        self._anki_buttons = []
        actions = {}
        for index, target in anchors:
            button = self.Gtk.Button(label="+")
            button.add_css_class("anki-add")
            button.set_can_focus(False)
            button.set_sensitive(self._recognised)
            button.set_tooltip_text("Add to Anki" if self._recognised else "Still reading the screen")
            button.connect("clicked", self._anki_clicked, target, region, character, consumed)
            self._anki_buttons.append(button)
            actions[len(preview) + index] = button
        fill_popup_body(self.Gtk, self.popup_body, (*preview, *lines), actions)

    def _anki_clicked(self, button, target, region, character, consumed) -> None:
        """Make the card now, from this frame's lines, and send it from a thread."""

        if self.mode == "closed" or self.anki is None:
            return
        found = None
        if region in self.regions:
            found = sentence_at(self.regions, self.regions.index(region), character)
        if isinstance(target, AlternativeReading):
            entry, length = target.entry, len(target.source)
            if found is not None:
                # The card spells the sentence the way the alternative reads it.
                text = found.text[: found.start] + target.source + found.text[found.start + length :]
                found = Sentence(text=text, start=found.start, pieces=found.pieces)
        else:
            entry, length = target, consumed
        today = time.strftime("%Y-%m-%d")
        deck, url = str(self.anki.get("deck", "")), str(self.anki.get("url", ""))
        override, display = str(self.anki.get("source", "")), str(self.anki.get("display", ""))
        button.remove_css_class("failed")
        button.set_sensitive(False)
        button.set_label("Adding…")
        button.set_tooltip_text(f'Adding to "{deck}"')

        def send() -> None:
            # Named here, off the main loop: a stuck X server takes the full
            # timeout to give up on.
            card = make_card(entry, found, length, card_source(override or game_name(display), today))
            try:
                AnkiConnect(url).add(deck, card)
            except AnkiDuplicate:
                outcome = ("In deck", "done", f'Already in "{deck}"', False)
            except AnkiUnavailable as exc:
                outcome = ("Anki closed", "failed", str(exc), True)
            except AnkiError as exc:
                outcome = ("Failed", "failed", str(exc), True)
            except Exception as exc:  # pragma: no cover - never leave the button spinning
                outcome = ("Failed", "failed", f"Could not add the card: {exc}", True)
            else:
                outcome = ("✓ Added", "done", f'Added to "{deck}"', False)
            self.GLib.idle_add(self._anki_finished, button, outcome)

        threading.Thread(target=send, name="jitenrt-anki", daemon=True).start()

    def _anki_finished(self, button, outcome) -> bool:
        if self.mode == "closed":
            return False
        label, style, tooltip, retry = outcome
        # A failure keeps its + so the button still says what clicking does.
        button.set_label(f"+ {label}" if retry else label)
        button.add_css_class(style)
        button.set_tooltip_text(tooltip + (" - click to try again" if retry else ""))
        button.set_sensitive(retry)
        if self.debug.enabled():
            self.debug.write(f"anki: {style} ({tooltip})")
        return False

    def _clear_popup_content(self) -> None:
        body = getattr(self, "popup_body", None)
        if body is not None:
            clear_popup_body(body)

    def _finish_popup_hide(self) -> bool:
        self._popup_hide_timeout_id = None
        if self._popup_hovered or self._locked:
            return False
        if self._hover_key is None and self.highlight is None and not self.popup.get_visible():
            return False
        self._hover_key = None
        self.highlight = None
        self._clear_hover_backdrop()
        self.popup.set_visible(False)
        self.canvas.queue_draw()
        return False

    def _click(self, _gesture, _press_count: int, x: float, y: float) -> None:
        """Lock the popup to the clicked word, move the lock, or release it. Empty
        space only unlocks a locked popup; unlocked, it closes the overlay."""

        if self.mode != "hover":
            return
        image_x, image_y = self._transform().to_image(x, y)
        hit = region_at(self.regions, image_x, image_y)
        if self._locked:
            same = hit is not None and (hit[0], hit[2]) == self._hover_key
            self._set_locked(False)
            # Unlocked, the hover follows the pointer again: a lookup for
            # another word, or the usual delayed hide over empty space.
            self._motion(None, x, y)
            if hit is not None and not same:
                self._set_locked(self.highlight is not None)
            return
        if hit is None:
            self.close()
            return
        self._motion(None, x, y)
        if self.highlight is not None and self.popup.get_visible():
            self._set_locked(True)

    def _lock_clicked(self, _gesture, _press_count: int, _x: float, _y: float) -> None:
        if self.mode == "hover" and self.popup.get_visible():
            self._set_locked(not self._locked)

    def _set_locked(self, locked: bool) -> None:
        if locked == self._locked:
            return
        self._locked = locked
        if locked:
            self._cancel_popup_hide()
        self._show_lock_state()
        if self.debug.enabled():
            self.debug.write(f"popup {'locked' if locked else 'unlocked'}")

    def _show_lock_state(self) -> None:
        self.lock_icon.set_tooltip_text(
            "Locked - click to unlock" if self._locked else "Click a word to lock its popup"
        )
        self.lock_icon.queue_draw()

    def _draw_lock(self, _area, context, width: int, height: int) -> None:
        """A padlock, shut and coloured when locked; drawn, so no icon theme is needed."""

        if self._locked:
            context.set_source_rgb(0x4F / 255, 0x46 / 255, 0xE5 / 255)
        else:
            context.set_source_rgb(0x9C / 255, 0xA3 / 255, 0xAF / 255)
        body_top = height * 0.5
        context.rectangle(1, body_top, width - 2, height - body_top - 1)
        context.fill()
        radius = (width - 2) / 2 - 2.5
        centre = width / 2
        # Shut, the shackle meets the body on both sides; open, it is lifted
        # and its right leg stops short of the body.
        top = body_top - radius - 1.5 - (0 if self._locked else 2)
        context.set_line_width(1.8)
        context.move_to(centre - radius, body_top)
        context.line_to(centre - radius, top + radius)
        context.arc(centre, top + radius, radius, math.pi, 2 * math.pi)
        if self._locked:
            context.line_to(centre + radius, body_top)
        context.stroke()

    def _key_pressed(self, _controller, keyval, _keycode, _state) -> bool:
        if keyval == self.Gdk.KEY_Escape:
            self.close()
            return True
        if (
            self.mode == "select"
            and self.selection_mode != "region"
            and keyval in (self.Gdk.KEY_Return, self.Gdk.KEY_KP_Enter)
        ):
            self._accept_selection(ImageSelection(0, 0, self.image.width, self.image.height))
            return True
        return False

    def _hide_ready_hint(self) -> bool:
        self._hint_timeout_id = None
        if self.mode == "hover" and self.regions:
            self.hint.set_visible(False)
        return False

    def _close_request(self, _window) -> bool:
        self._dispose()
        return False

    def _dispose(self) -> None:
        """Release all per-scan native and Python resources deterministically."""

        if self.mode == "closed":
            return
        self.mode = "closed"
        if self._hint_timeout_id is not None:
            self.GLib.source_remove(self._hint_timeout_id)
            self._hint_timeout_id = None
        if self._popup_hide_timeout_id is not None:
            self.GLib.source_remove(self._popup_hide_timeout_id)
            self._popup_hide_timeout_id = None
        if self._popup_settle_id is not None:
            self.GLib.source_remove(self._popup_settle_id)
            self._popup_settle_id = None
        self._popup_hovered = False
        # Releasing the trigger closes the peek, and a lock never outlives it.
        self._locked = False
        # A card still on its way to Anki finds the overlay closed and leaves
        # its button alone.
        self._anki_buttons = []
        self.spinner.stop()
        self.picture.set_paintable(None)
        self._clear_popup_content()
        self.popup.set_visible(False)
        self.regions = ()
        self.highlight = None
        self._clear_hover_backdrop()
        self.selection = None
        self._hover_key = None
        self._drag_start = None
        self._drag_end = None
        self.on_selection = None
        self.image.close()
        if not self._close_notified:
            self._close_notified = True
            callback = self.on_close
            self.on_close = None
            if callback:
                callback(self)


# Compatibility for code that imported the MVP class name.
FreezeOverlay = ScanOverlay
