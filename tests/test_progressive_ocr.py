"""recognize_progressively() ends on exactly recognize()'s page, whatever order it
reads lines in. Real models; skipped without the MangaOCR model or a CJK font."""

from __future__ import annotations

import glob
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from real_frames import frame_path, frame_text

from jitenrt.config import Config
from jitenrt.mangaocr import _distance_to_box, missing_model_files
from jitenrt.ocr import OcrEngine, PaddleOcrBackend, _row_bands, _settled_in

LINES = (
    "僕たちにとって、夜空とは",
    "写真や絵画に登場する遠い背景だ。",
    "答えは……本当にある。",
    "ここは図書館だ。",
)


def _font():
    for pattern in (
        "/usr/share/fonts/**/NotoSansCJK-Regular.ttc",
        "/usr/local/share/fonts/**/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/**/VL-Gothic-Regular.ttf",
        "/usr/local/share/fonts/**/VL-Gothic-Regular.ttf",
    ):
        found = glob.glob(pattern, recursive=True)
        if found:
            return ImageFont.truetype(found[0], 44)
    pytest.skip("no CJK font installed")


@pytest.fixture(scope="module")
def page():
    font = _font()
    image = Image.new("RGB", (1400, 520), (18, 20, 28))
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(LINES):
        draw.text((80, 60 + index * 110), line, font=font, fill=(240, 240, 245))
    return image


def _engine(tmp_path_factory, backend: str) -> OcrEngine:
    config = Config(tmp_path_factory.mktemp(backend) / "config.json")
    config.set("ocr.backend", backend)
    engine = OcrEngine(config)
    try:
        engine.load()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"{backend} backend unavailable: {exc}")
    return engine


@pytest.fixture(scope="module")
def manga(tmp_path_factory):
    if missing_model_files():
        pytest.skip("MangaOCR model is not prepared on this machine")
    return _engine(tmp_path_factory, "manga")


def _cold(engine):
    engine.backend._detection_cache.clear()
    engine.backend._recognition_cache.clear()


def test_the_finished_page_matches_recognize_in_any_reading_order(manga, page):
    _cold(manga)
    expected = manga.recognize(page)
    assert len(expected) >= 3, expected

    for point in (None, (100, 480), (1300, 40), (700, 280)):
        _cold(manga)
        result = manga.recognize_progressively(page, priority=lambda point=point: point)
        assert result == expected, point


def test_progress_reports_the_line_under_the_pointer_first(manga, page):
    _cold(manga)
    reports = []
    last_line = (80 + 300, 60 + 3 * 110 + 20)  # inside the last line

    final = manga.recognize_progressively(
        page, priority=lambda: last_line, on_progress=reports.append
    )

    assert reports, "a page of several lines reports before it finishes"
    assert len(reports[0]) == 1
    assert "図書館" in reports[0][0].text
    # Each report holds one more finished line than the last.
    assert [len(report) for report in reports] == list(range(1, len(reports) + 1))
    assert len(final) >= len(reports[-1])


def test_cancelling_returns_none_before_the_page_is_read(manga, page):
    _cold(manga)
    checks = []

    def cancelled() -> bool:
        checks.append(1)
        return len(checks) > 2

    assert manga.recognize_progressively(page, cancelled=cancelled) is None


def test_a_cancelled_job_waiting_for_the_lock_never_starts(manga, page):
    assert manga.recognize_progressively(page, cancelled=lambda: True) is None


def test_paddle_reads_the_page_at_once_and_still_matches(tmp_path_factory, page):
    paddle = _engine(tmp_path_factory, "paddle")
    _cold(paddle)
    expected = paddle.recognize(page)
    _cold(paddle)
    reports = []

    assert paddle.recognize_progressively(page, priority=lambda: (0, 0), on_progress=reports.append) == expected
    assert reports == []


def test_warm_up_runs_without_a_page(manga):
    manga.warm_up()


def _rectangle(left, top, right, bottom):
    return np.asarray([[left, top], [right, top], [right, bottom], [left, bottom]], dtype=np.float32)


def test_distance_to_box_is_zero_inside_and_counts_across_lines_four_times():
    box = _rectangle(10, 10, 110, 40)  # horizontal

    assert _distance_to_box(box, (50, 20)) == 0
    assert _distance_to_box(box, (0, 25)) == 10  # along the line
    assert _distance_to_box(box, (50, 50)) == 40  # 10 across it
    tall = _rectangle(10, 10, 40, 110)  # vertical text: columns are the lines
    assert _distance_to_box(tall, (25, 0)) == 10
    assert _distance_to_box(tall, (50, 50)) == 40


def test_the_rest_of_the_hovered_line_is_read_before_the_line_above():
    """A tile seam split the hovered line; the line above was nearer."""

    line_above = _rectangle(579, 1166, 1246, 1209)
    left_half = _rectangle(573, 1229, 947, 1289)
    right_half = _rectangle(868, 1243, 1573, 1285)
    pointer = (700, 1260)  # on the left half

    assert _distance_to_box(left_half, pointer) == 0
    assert _distance_to_box(right_half, pointer) < _distance_to_box(line_above, pointer)


# --- the tile row under the pointer first ------------------------------------


def test_row_bands_give_each_row_the_part_no_neighbour_covers():
    assert _row_bands(1440, 960, 96) == [(0, 960, 0, 864), (864, 1440, 960, 1440)]
    assert _row_bands(1080, 960, 96) == [(0, 960, 0, 864), (864, 1080, 960, 1080)]
    assert _row_bands(520, 960, 96) == [(0, 520, 0, 520)]


def test_a_line_is_settled_only_a_line_height_clear_of_the_other_row():
    bottom_band = (0, 960, 2560, 1440)
    top_band = (0, 0, 2560, 864)

    assert _settled_in(_rectangle(600, 1000, 1700, 1040), bottom_band, 1440)
    assert not _settled_in(_rectangle(600, 990, 1700, 1030), bottom_band, 1440)
    assert _settled_in(_rectangle(600, 1400, 1700, 1440), bottom_band, 1440)  # frame edge
    assert _settled_in(_rectangle(600, 800, 1700, 830), top_band, 1440)
    assert not _settled_in(_rectangle(600, 810, 1700, 840), top_band, 1440)


def _pointer_row_run(pointers, *, height=1440, width=2560, cache=32, cancel_after=None):
    """_detect_pointer_row on a stub; `pointers` answers priority() in turn."""

    detected = []
    answers = iter(pointers)
    last = [None]

    def priority():
        last[0] = next(answers, last[0])
        return last[0]

    stub = SimpleNamespace(
        _tile_size=960,
        _tile_overlap=96,
        _detection_cache_limit=cache,
        _detect_tile=lambda _image, left, top, right, bottom: detected.append((left, top)),
    )
    image = np.zeros((height, width, 3), dtype=np.uint8)
    band = PaddleOcrBackend._detect_pointer_row(
        stub,
        image,
        priority,
        lambda: cancel_after is not None and len(detected) >= cancel_after,
    )
    return band, detected


BOTTOM_ROW = [(0, 864), (864, 864), (1728, 864)]
TOP_ROW = [(0, 0), (864, 0), (1728, 0)]


def test_the_pointers_row_is_detected_alone_and_returned_as_a_band():
    band, detected = _pointer_row_run([(1200, 1100)])

    assert band == (0, 960, 2560, 1440)
    assert detected == BOTTOM_ROW


def test_until_the_pointer_is_known_the_bottom_row_goes_first():
    band, detected = _pointer_row_run([None, None, (1200, 400)])

    assert band == (0, 0, 2560, 864)
    assert detected == BOTTOM_ROW[:2] + TOP_ROW


def test_a_pointer_between_rows_or_never_known_detects_everything_and_returns_none():
    for pointers in ([(1200, 900)], [None]):
        band, detected = _pointer_row_run(pointers)

        assert band is None
        assert sorted(detected) == sorted(BOTTOM_ROW + TOP_ROW)
        assert detected[:3] == BOTTOM_ROW


def test_no_row_goes_first_on_one_row_or_without_room_in_the_cache():
    assert _pointer_row_run([(100, 100)], height=520) == (None, [])
    assert _pointer_row_run([(1200, 1100)], cache=11) == (None, [])


def test_cancelling_between_tiles_returns_false():
    band, detected = _pointer_row_run([(1200, 1100)], cancel_after=1)

    assert band is False
    assert len(detected) == 1


DIALOGUE = (1200, 1170)  # on the dialogue line


@pytest.fixture(scope="module")
def frame():
    return Image.open(frame_path("vn_seam.png")).convert("RGB")


@pytest.fixture(scope="module")
def frame_expected(manga, frame):
    _cold(manga)
    return manga.recognize(frame)


@pytest.mark.parametrize(
    "pointers",
    [[DIALOGUE], [None, None, DIALOGUE], [(1280, 300)], [(1280, 900)], [None]],
    ids=["dialogue", "dialogue-late", "top-row", "between-rows", "never"],
)
def test_row_first_ends_on_the_page_recognize_gives(manga, frame, frame_expected, pointers):
    answers = iter(pointers)
    last = [None]

    def priority():
        last[0] = next(answers, last[0])
        return last[0]

    _cold(manga)
    assert manga.recognize_progressively(frame, priority=priority, on_progress=lambda _page: None) == frame_expected


def test_row_first_takes_early_readings_over_without_the_recognition_cache(manga, frame, frame_expected):
    backend = manga.backend
    limit = backend._recognition_cache_limit
    backend._recognition_cache_limit = 0
    reads = []
    original = backend._recognize_boxes
    backend._recognize_boxes = lambda image, boxes, indices=None: reads.append(1) or original(image, boxes, indices)
    try:
        _cold(manga)
        result = manga.recognize_progressively(frame, priority=lambda: DIALOGUE, on_progress=lambda _page: None)
    finally:
        backend._recognition_cache_limit = limit
        del backend._recognize_boxes

    assert result == frame_expected
    # Every line read exactly once: the early dialogue line is not read again.
    assert len(reads) == len(backend._detect_boxes(backend._bgr(frame)))


def test_the_dialogue_line_is_reported_before_the_top_row_is_detected(manga, frame):
    backend = manga.backend
    tiles = []
    original = backend._detect_tile
    backend._detect_tile = lambda image, left, top, right, bottom: tiles.append(top) or original(
        image, left, top, right, bottom
    )
    first_report = []

    def progress(page):
        if not first_report:
            first_report.append((list(tiles), [region.text for region in page]))

    try:
        _cold(manga)
        manga.recognize_progressively(frame, priority=lambda: DIALOGUE, on_progress=progress)
    finally:
        del backend._detect_tile

    tiles_so_far, texts = first_report[0]
    assert 0 not in tiles_so_far, "no top-row tile before the first report"
    assert any(text.endswith(frame_text("vn_seam.png", "line_end")) for text in texts), texts


def test_an_unsettled_line_under_the_pointer_reads_nothing_early(manga, frame, frame_expected):
    """A line under the pointer that reaches into the row overlap waits for the
    full page, so nothing is read early."""

    backend = manga.backend
    tiles = []
    original = backend._detect_tile
    backend._detect_tile = lambda image, left, top, right, bottom: tiles.append(top) or original(
        image, left, top, right, bottom
    )
    first_report = []

    def progress(page):
        if not first_report:
            first_report.append((list(tiles), [region.text for region in page]))

    try:
        _cold(manga)
        result = manga.recognize_progressively(frame, priority=lambda: (630, 1035), on_progress=progress)
    finally:
        del backend._detect_tile

    assert result == frame_expected
    tiles_so_far, texts = first_report[0]
    assert 0 in tiles_so_far, "the first report waited for the full page"
    assert texts == [frame_expected[0].text], texts
