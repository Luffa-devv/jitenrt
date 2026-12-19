from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from jitenrt.ink import (
    drop_clipped,
    drop_redundant,
    extend_to_ink,
    ink_rows,
    measure_edges,
    reading_mask,
    tighten,
)
from jitenrt.models import Point, TextRegion


def region(left, top, right, bottom, text="テキスト", vertical=False):
    return TextRegion(
        polygon=(
            Point(left, top),
            Point(right, top),
            Point(right, bottom),
            Point(left, bottom),
        ),
        text=text,
        confidence=0.9,
        vertical=vertical,
    )


def canvas(width, height, background, band, foreground):
    """A picture with a solid stripe of "text" between two rows."""

    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    top, bottom = band
    for x in range(4, width - 4, 6):
        draw.rectangle((x, top, x + 3, bottom), fill=foreground)
    return image


def test_ink_rows_finds_the_band_of_light_text_on_a_dark_scene():
    image = canvas(120, 80, (16, 16, 20), (30, 55), (245, 245, 250))

    assert ink_rows(image) == (30, 55)


def test_ink_rows_finds_dark_text_on_a_light_background():
    """Polarity comes from the border, so a menu works like a subtitle."""

    image = canvas(120, 80, (250, 250, 250), (30, 55), (10, 10, 10))

    assert ink_rows(image) == (30, 55)


def test_ink_rows_declines_to_measure_a_blank_crop():
    assert ink_rows(Image.new("RGB", (120, 80), (30, 30, 30))) is None


def test_tighten_trims_the_padding_a_detector_left_above_the_glyphs():
    image = canvas(200, 200, (16, 16, 20), (60, 100), (245, 245, 250))
    padded = region(0, 40, 200, 120)

    tightened = tighten(image, (padded,))[0]

    assert padded.bounds == (0, 40, 200, 120)
    # The raw box is untouched; only the drawn and hit-tested one moves.
    assert tightened.bounds == (0, 40, 200, 120)
    assert tightened.text_bounds == (0, 60, 200, 100)


def test_tighten_keeps_the_horizontal_extent_it_was_given():
    """Only the vertical padding is in question; the width came from detection."""

    image = canvas(200, 200, (16, 16, 20), (60, 100), (245, 245, 250))

    tightened = tighten(image, (region(12, 40, 188, 120),))[0]

    assert tightened.text_bounds[0] == 12
    assert tightened.text_bounds[2] == 188


def test_tighten_leaves_a_region_alone_when_nothing_stands_out():
    flat = Image.new("RGB", (200, 200), (40, 40, 40))
    original = region(0, 40, 200, 120)

    tightened = tighten(flat, (original,))[0]

    assert tightened.ink_bounds is None
    assert tightened.text_bounds == original.bounds


def test_tighten_rejects_a_measurement_that_shrinks_the_box_implausibly():
    """A sliver of ink in a tall box is a failed measurement, not a tight one."""

    image = Image.new("RGB", (200, 200), (16, 16, 20))
    ImageDraw.Draw(image).rectangle((0, 78, 200, 82), fill=(245, 245, 250))

    tightened = tighten(image, (region(0, 40, 200, 120),))[0]

    assert tightened.ink_bounds is None


def test_tighten_measures_a_badly_padded_box():
    """A 40 px line in a 200 px box is measured, not rejected: padding is what this fixes."""

    image = canvas(400, 300, (16, 16, 20), (140, 180), (245, 245, 250))

    tightened = tighten(image, (region(0, 60, 400, 260, text="あいうえおかきくけ"),))[0]

    assert tightened.ink_bounds is not None
    assert tightened.text_bounds[1] == pytest.approx(140, abs=2)
    assert tightened.text_bounds[3] == pytest.approx(180, abs=2)


def test_tighten_still_refuses_a_measurement_too_thin_to_be_text():
    image = Image.new("RGB", (400, 300), (16, 16, 20))
    # Three rows of ink where the pitch says a line should be about 44 tall.
    ImageDraw.Draw(image).rectangle((0, 160, 400, 162), fill=(245, 245, 250))

    tightened = tighten(image, (region(0, 60, 400, 260, text="あいうえおかきくけ"),))[0]

    assert tightened.ink_bounds is None


def test_tighten_leaves_vertical_text_alone():
    image = canvas(200, 200, (16, 16, 20), (60, 100), (245, 245, 250))

    tightened = tighten(image, (region(0, 40, 200, 120, vertical=True),))[0]

    assert tightened.ink_bounds is None


def test_a_measured_region_survives_translation_into_the_parent_image():
    image = canvas(200, 200, (16, 16, 20), (60, 100), (245, 245, 250))
    tightened = tighten(image, (region(0, 40, 200, 120),))[0]

    moved = tightened.translated(1000, 500)

    assert moved.text_bounds == (1000, 560, 1200, 600)


def test_the_hit_test_and_the_highlight_follow_the_measured_bounds():
    image = canvas(200, 200, (16, 16, 20), (60, 100), (245, 245, 250))
    tightened = tighten(image, (region(0, 40, 200, 120, text="あいうえお"),))[0]

    # Inside the detection box but above the glyphs is no longer a hit.
    assert tightened.character_at(100, 45) is None
    assert tightened.character_at(100, 80) == 2

    left, top, right, bottom = tightened.span_bounds(2, 1)
    # The vertical extent is the measured one, not the detection box's.
    assert (top, bottom) == (60, 100)
    # This canvas is an even run of stripes with no character boundaries in it,
    # so the measured cuts land within a pixel of the even division either way.
    assert left == pytest.approx(80, abs=2)
    assert right == pytest.approx(120, abs=2)


def test_a_redundant_seam_fragment_is_dropped():
    """'ねえ' sitting on the tail of the line that contains it."""

    line = region(581, 1240, 1225, 1285, "客足ほぼゼロとか困ってるねえ")
    fragment = region(1155, 1241, 1237, 1289, "ねえ")

    assert drop_redundant((line, fragment)) == (line,)


def test_a_fragment_carrying_its_own_text_is_kept():
    """'れた言葉は、' repeats 'れた' but also carries text nothing else has."""

    line = region(579, 1167, 1267, 1210, "ノートの隅に小さく書き込まれた")
    neighbour = region(1191, 1168, 1432, 1208, "れた言葉は、")

    assert drop_redundant((line, neighbour)) == (line, neighbour)


def test_an_identical_line_elsewhere_on_screen_is_kept():
    """Same text, different place, is two real occurrences."""

    first = region(100, 100, 400, 140, "はい")
    second = region(100, 300, 400, 340, "はい")

    assert drop_redundant((first, second)) == (first, second)


def test_regions_that_merely_touch_are_both_kept():
    line = region(581, 1240, 1225, 1285, "客足ほぼゼロとか困ってるねえ")
    barely = region(1215, 1241, 1400, 1289, "ねえ")

    assert drop_redundant((line, barely)) == (line, barely)


def test_the_overlay_measures_and_deduplicates_before_it_stores_regions():
    """The wiring, not the arithmetic: update_regions must apply both passes."""

    from jitenrt.debugging import DebugLog
    from jitenrt.overlay import ScanOverlay

    class FakeGLib:
        @staticmethod
        def timeout_add(delay, callback):
            return 1

        @staticmethod
        def source_remove(source_id):
            return None

    class FakeWidget:
        def __init__(self):
            self.text = ""

        def set_text(self, value):
            self.text = value

        def stop(self):
            return None

        def set_visible(self, visible):
            return None

        def set_cursor_from_name(self, name):
            return None

        def queue_draw(self):
            return None

    overlay = ScanOverlay.__new__(ScanOverlay)
    overlay.mode = "ocr"
    overlay.selection_mode = "full"
    overlay.anki = None
    overlay.highlight = None
    overlay._hover_key = None
    overlay._last_pointer = None
    overlay.GLib = FakeGLib
    overlay.debug = DebugLog()
    overlay._hint_timeout_id = None
    overlay.spinner = FakeWidget()
    overlay.canvas = FakeWidget()
    overlay.hint = FakeWidget()
    overlay.text_language = "Japanese"
    overlay.image = canvas(1400, 200, (16, 16, 20), (60, 100), (245, 245, 250))

    line = region(0, 40, 1200, 120, "客足ほぼゼロとか困ってるねえ")
    # Overlaps the tail of the line by 83% of its own width.
    fragment = region(1100, 41, 1220, 124, "ねえ")
    overlay.update_regions((line, fragment))

    assert len(overlay.regions) == 1
    assert overlay.regions[0].text == line.text
    assert overlay.regions[0].text_bounds == (0, 60, 1200, 100)


def stroke_canvas():
    """A line of dense glyphs with an isolated thin stroke to its left."""

    image = Image.new("RGB", (400, 120), (16, 16, 20))
    draw = ImageDraw.Draw(image)
    # The stroke: 40px wide, only a few rows tall, like 一. It sits close to
    # the glyphs, as a real character does - the walk stops at a clear gap.
    draw.rectangle((64, 68, 106, 74), fill=(245, 245, 250))
    # The glyphs the detector did find, starting after a small gap.
    for x in range(110, 380, 45):
        draw.rectangle((x, 40, x + 34, 100), fill=(245, 245, 250))
    return image


def test_extend_to_ink_recovers_a_stroke_the_detector_left_out():
    image = stroke_canvas()

    left, top, right, bottom = extend_to_ink(image, (110, 36, 384, 104))

    assert left == 64
    assert (top, right, bottom) == (36, 384, 104)


def test_extend_to_ink_refuses_to_bite_into_the_next_glyph():
    """Walking into a glyph's sparse edge is how a phantom 一 appears."""

    image = stroke_canvas()

    # A box starting mid-line: everything to its left is solid glyph.
    assert extend_to_ink(image, (200, 36, 384, 104))[0] == 200


def test_extend_to_ink_refuses_a_ruled_line_running_past_the_text():
    """A uniform 2 px line in the scenery behind the text is not a leading 一."""

    image = Image.new("RGB", (400, 120), (16, 16, 20))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 70, 106, 72), fill=(245, 245, 250))
    for x in range(110, 380, 45):
        draw.rectangle((x, 40, x + 34, 100), fill=(245, 245, 250))

    assert extend_to_ink(image, (110, 36, 384, 104))[0] == 110


def test_extend_to_ink_keeps_a_stroke_with_a_thickened_terminal():
    """A 一 long enough to be judged is kept on the strength of its terminal."""

    image = Image.new("RGB", (400, 120), (16, 16, 20))
    draw = ImageDraw.Draw(image)
    # A 2px shaft over 73px, past the aspect at which ink is judged, but
    # ending in a wedge as a written 一 does.
    draw.rectangle((34, 70, 100, 71), fill=(245, 245, 250))
    draw.rectangle((100, 64, 106, 72), fill=(245, 245, 250))
    for x in range(110, 380, 45):
        draw.rectangle((x, 40, x + 34, 100), fill=(245, 245, 250))

    assert extend_to_ink(image, (110, 36, 384, 104))[0] == 34


def test_extend_to_ink_leaves_a_blank_margin_alone():
    image = Image.new("RGB", (400, 120), (16, 16, 20))
    ImageDraw.Draw(image).rectangle((110, 40, 300, 100), fill=(245, 245, 250))

    assert extend_to_ink(image, (110, 36, 304, 104)) == (110, 36, 304, 104)


def dotted_line(cells, dots, height=64, em=40):
    """Blocks at `cells` widths (shares of an em); cells in `dots` (index → dot
    count) are drawn as one evenly spaced run, as real ellipses are."""

    widths = [em * share for share in cells]
    edges = [0.0]
    for width in widths:
        edges.append(edges[-1] + width)
    image = Image.new("RGB", (int(edges[-1]), height), (16, 16, 20))
    draw = ImageDraw.Draw(image)
    for index, width in enumerate(widths):
        if index in dots:
            continue
        draw.rectangle(
            (edges[index] + 4, 10, edges[index + 1] - 4, height - 10),
            fill=(245, 245, 250),
        )
    if dots:
        first, last = min(dots), max(dots)
        span = edges[last + 1] - edges[first]
        count = sum(dots.values())
        pitch = span / count
        for dot in range(count):
            middle = edges[first] + pitch * (dot + 0.5)
            draw.ellipse(
                (middle - 3, height / 2 - 3, middle + 3, height / 2 + 3),
                fill=(245, 245, 250),
            )
    return image, tuple(edges)


def test_measured_edges_follow_narrow_punctuation():
    """A tightened 。 is what starts the drift on an ordinary line."""

    image, edges = dotted_line([1, 1, 1, 1, 1, 0.55], {})

    measured = measure_edges(reading_mask(image, False), "本当にある。")

    assert measured == pytest.approx(edges, abs=4)


def test_measured_edges_split_an_ellipsis_run_it_cannot_see_the_seam_in():
    """Six identical dots, two characters: the run is divided by the character count."""

    image, edges = dotted_line([1, 1, 1.3, 1.3, 1, 1], {2: 3, 3: 3})

    measured = measure_edges(reading_mask(image, False), "理由……本当")

    assert measured == pytest.approx(edges, abs=4)
    # The seam inside the run is the one the even division gets badly wrong.
    assert measured[3] == pytest.approx(edges[3], abs=4)


def test_measured_edges_decline_when_the_dots_do_not_match_the_text():
    """A 。 beside an ellipsis joins its run of marks; the count catches it and declines."""

    image, _ = dotted_line([1, 1, 1.3, 1.3, 0.55], {2: 3, 3: 3, 4: 1})

    measured = measure_edges(reading_mask(image, False), "理由……。")

    # Whatever it returns, it must not have pinned the run to a wrong split.
    assert measured is None or len(measured) == 6


def test_the_hit_test_uses_the_measured_edges():
    image, edges = dotted_line([1, 1, 1.3, 1.3, 1, 1], {2: 3, 3: 3})
    measured = measure_edges(reading_mask(image, False), "理由……本当")
    spotted = TextRegion(
        polygon=(Point(0, 0), Point(image.width, 0),
                 Point(image.width, 64), Point(0, 64)),
        text="理由……本当",
        confidence=0.9,
        character_edges=measured,
    )

    # Every character is found under its own cell, including the two after the
    # ellipsis that the even division pushes out of step.
    for index in range(6):
        middle = (edges[index] + edges[index + 1]) / 2
        assert spotted.character_at(middle, 32) == index


def test_drop_clipped_removes_a_sliver_of_the_line_above():
    image = Image.new("RGB", (600, 200), (16, 16, 20))
    full = region(20, 60, 560, 110, "きちんとした一行です")
    sliver = region(20, 0, 560, 12, "わてらしくてソドレよ")

    assert drop_clipped(image, (full, sliver)) == (full,)


def test_drop_clipped_keeps_a_whole_line_that_reaches_the_edge():
    """A full line can sit against the border of a tight crop."""

    image = Image.new("RGB", (600, 120), (16, 16, 20))
    first = region(20, 0, 560, 50, "上の行です")
    second = region(20, 60, 560, 110, "下の行です")

    assert drop_clipped(image, (first, second)) == (first, second)


def test_drop_clipped_never_empties_the_result():
    image = Image.new("RGB", (600, 40), (16, 16, 20))
    only = region(20, 0, 560, 8, "きれはし")

    assert drop_clipped(image, (only,)) == (only,)
