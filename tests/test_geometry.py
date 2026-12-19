from __future__ import annotations

from jitenrt.models import Point, TextRegion
from jitenrt.overlay import (
    ImageTransform,
    popup_placement,
    region_at,
    selection_from_widget,
)


def test_image_contain_transform():
    transform = ImageTransform.contain(1920, 1080, 1280, 800)
    assert round(transform.scale, 4) == round(1280 / 1920, 4)
    assert transform.offset_x == 0
    assert transform.offset_y == 40
    x, y = transform.to_image(*transform.to_widget(500, 250))
    assert (round(x), round(y)) == (500, 250)


def test_horizontal_character_mapping_and_span():
    region = TextRegion(
        polygon=(Point(100, 50), Point(500, 50), Point(500, 100), Point(100, 100)),
        text="日本語です",
        confidence=0.9,
    )
    assert region.character_at(110, 75) == 0
    assert region.character_at(310, 75) == 2
    assert region.span_bounds(1, 2) == (180.0, 50, 340.0, 100)


def test_vertical_character_mapping():
    region = TextRegion(
        polygon=(Point(10, 10), Point(50, 10), Point(50, 410), Point(10, 410)),
        text="縦書き",
        confidence=0.9,
        vertical=True,
    )
    assert region.character_at(30, 30) == 0
    assert region.character_at(30, 300) == 2


def test_drag_selection_maps_to_image_pixels_with_letterboxing():
    transform = ImageTransform.contain(1920, 1080, 1280, 800)
    selection = selection_from_widget(
        (100, 140), (900, 540), transform, image_width=1920, image_height=1080
    )

    assert selection is not None
    assert selection.box == (150, 150, 1350, 750)


def test_drag_selection_clamps_to_captured_image():
    transform = ImageTransform.contain(1920, 1080, 1280, 800)
    selection = selection_from_widget(
        (-100, -100), (1400, 900), transform, image_width=1920, image_height=1080
    )

    assert selection is not None
    assert selection.box == (0, 0, 1920, 1080)


def test_tiny_drag_is_not_accepted():
    transform = ImageTransform.contain(1920, 1080, 1280, 800)
    assert selection_from_widget(
        (100, 100), (108, 110), transform, image_width=1920, image_height=1080
    ) is None


def test_cropped_ocr_region_translates_back_to_monitor_coordinates():
    cropped = TextRegion(
        polygon=(Point(10, 20), Point(110, 20), Point(110, 50), Point(10, 50)),
        text="可能",
        confidence=0.97,
    )
    translated = cropped.translated(400, 250)

    assert translated.bounds == (410, 270, 510, 300)
    hit = region_at((translated,), 460, 285)
    assert hit is not None
    assert hit[2] == 1


def test_large_popup_is_kept_inside_the_viewport():
    placement = popup_placement(
        520,
        80,
        viewport_width=1920,
        viewport_height=600,
        popup_width=480,
        natural_height=1400,
    )

    assert placement.max_height == 560
    assert placement.y >= 18
    assert placement.y + placement.max_height <= 600 - 18


def test_popup_moves_above_and_left_near_the_bottom_right_edge():
    """Near a corner the card flips inward rather than being clipped."""

    placement = popup_placement(
        1880,
        1020,
        viewport_width=1920,
        viewport_height=1080,
        popup_width=480,
        natural_height=500,
    )
    box = (placement.x, placement.y, placement.x + 480, placement.y + 500)

    assert box[0] >= 0 and box[1] >= 0
    assert box[2] <= 1920 and box[3] <= 1080
    # It has to flip up and left; anchored at the pointer it would be clipped.
    assert placement.x < 1880
    assert placement.y < 1020
    # And it must not settle under the cursor, which would latch
    # _popup_hovered and stop the popup ever hiding.
    assert not (box[0] <= 1880 <= box[2] and box[1] <= 1020 <= box[3])


def test_popup_never_settles_under_the_pointer():
    """The card sitting under the cursor is what made dismissal feel stuck."""

    for pointer_x in range(0, 1920, 97):
        for pointer_y in range(0, 1080, 53):
            for natural in (80, 300, 560):
                placement = popup_placement(
                    pointer_x,
                    pointer_y,
                    viewport_width=1920,
                    viewport_height=1080,
                    popup_width=480,
                    natural_height=natural,
                )
                height = min(natural, placement.max_height)
                box = (
                    placement.x,
                    placement.y,
                    placement.x + 480,
                    placement.y + height,
                )
                assert not (
                    box[0] <= pointer_x <= box[2] and box[1] <= pointer_y <= box[3]
                ), f"popup covers the pointer at {pointer_x},{pointer_y}"


def test_popup_keeps_clear_of_the_word_being_looked_up():
    """The reported bug: the card landed on the next line of dialogue."""

    upper = (60.0, 20.0, 1250.0, 80.0)
    lower = (60.0, 110.0, 1250.0, 175.0)
    hovered = (540.0, 20.0, 610.0, 80.0)

    placement = popup_placement(
        560,
        50,
        viewport_width=1920,
        viewport_height=1080,
        popup_width=480,
        natural_height=300,
        avoid=(upper, lower),
        protect=hovered,
    )
    box = (placement.x, placement.y, placement.x + 480, placement.y + 300)

    def intersects(first, second):
        return (
            min(first[2], second[2]) - max(first[0], second[0]) > 0
            and min(first[3], second[3]) - max(first[1], second[1]) > 0
        )

    assert not intersects(box, hovered)
    assert not intersects(box, lower)
    assert not intersects(box, upper)


def test_the_hovered_span_is_never_covered_on_a_dense_page():
    """Other lines may be covered when the page is full; the hovered one may not."""

    lines = tuple(
        (60.0, 40.0 + index * 70, 1250.0, 95.0 + index * 70) for index in range(13)
    )
    for line in lines:
        hovered = (500.0, line[1], 570.0, line[3])
        placement = popup_placement(
            540,
            (line[1] + line[3]) / 2,
            viewport_width=1920,
            viewport_height=1080,
            popup_width=480,
            natural_height=300,
            avoid=lines,
            protect=hovered,
        )
        box = (placement.x, placement.y, placement.x + 480, placement.y + 300)
        assert not (
            min(box[2], hovered[2]) - max(box[0], hovered[0]) > 0
            and min(box[3], hovered[3]) - max(box[1], hovered[1]) > 0
        )
