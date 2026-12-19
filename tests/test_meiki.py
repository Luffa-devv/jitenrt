"""The MeikiOCR backend (meiki.py); tests needing its models or real
frames skip without them."""

from __future__ import annotations

import numpy as np
import pytest
from real_frames import frame_path, frame_text

from jitenrt.config import Config
from jitenrt.meiki import MeikiBackend, characters_from, missing_model_files, without_contained
from jitenrt.ocr import OcrEngine, OcrUnavailable


def test_a_piece_of_a_line_is_dropped_but_its_neighbours_are_not():
    line = (779, 1202, 1780, 1237)
    piece = (779, 1202, 1000, 1237)  # the line's first word, inside it
    tag = (867, 1165, 922, 1192)  # a small tag just above it
    assert sorted(without_contained([piece, line, tag])) == sorted([line, tag])


def test_overlapping_characters_keep_the_likelier_and_offer_the_other():
    codes = np.array([ord("局"), ord("帰"), ord("の")])
    boxes = np.array([[10, 0, 40, 32], [12, 0, 41, 32], [44, 0, 70, 32]], dtype=float)
    scores = np.array([0.8, 0.15, 0.9])
    text, mean, rivals = characters_from(codes, boxes, scores, 960)
    assert text == "局の"
    assert mean == pytest.approx(0.85)
    assert rivals == [(("帰", 0.15),), ()]


def test_characters_under_the_floor_and_in_the_padding_are_ignored():
    codes = np.array([ord("あ"), ord("い")])
    boxes = np.array([[0, 0, 30, 32], [500, 0, 530, 32]], dtype=float)
    scores = np.array([0.05, 0.9])
    # The line ends at 100 px; the rest of the 960 is padding.
    text, _, _ = characters_from(codes, boxes, scores, 100)
    assert text == "い"
    assert characters_from(codes[:1], boxes[:1], scores[:1], 100)[0] == ""


def test_faint_punctuation_is_dropped_but_a_faint_letter_is_not():
    # 異能・ - the ・ is a mark past the end of a cut piece, at 0.137.
    codes = np.array([ord("異"), ord("能"), ord("・"), ord("ね")])
    boxes = np.array([[0, 0, 30, 32], [32, 0, 62, 32], [64, 0, 70, 32], [100, 0, 130, 32]], dtype=float)
    scores = np.array([0.94, 0.94, 0.137, 0.15])
    assert characters_from(codes, boxes, scores, 960)[0] == "異能ね"


def _bars(widths_and_gaps: list[tuple[int, int]], height: int = 40) -> np.ndarray:
    """A BGR line of white glyph-like bars on black, each (width, gap after)."""

    total = sum(width + gap for width, gap in widths_and_gaps)
    crop = np.zeros((height, total, 3), dtype=np.uint8)
    position = 0
    for width, gap in widths_and_gaps:
        crop[6 : height - 6, position : position + width] = 255
        position += width + gap
    return crop


def _glyphs(piece: np.ndarray) -> int:
    filled = piece[:, :, 0].max(axis=0) > 0
    return int(np.count_nonzero(filled[1:] & ~filled[:-1]) + filled[0])


def _cutting_backend(reads: list[np.ndarray]) -> MeikiBackend:
    import cv2

    backend = object.__new__(MeikiBackend)
    backend.cv2 = cv2

    def read_piece(piece):
        reads.append(piece)
        count = _glyphs(piece)
        return "字" * count, 0.9, [()] * count

    backend._read_piece = read_piece
    return backend


def test_a_line_past_the_recogniser_s_reach_is_read_in_pieces_cut_between_glyphs():
    # 60 glyphs on a 60:1 line, past the recogniser's 48 characters.
    pytest.importorskip("cv2")
    crop = _bars([(30, 10)] * 60)
    reads: list[np.ndarray] = []
    text, score, rivals = _cutting_backend(reads)._read_line(crop)
    assert len(reads) == 3
    # Each fits the recogniser's 960x32 input at full height; the cuts move
    # to gaps, so a piece may run past the nominal 24:1.
    assert all(piece.shape[1] / piece.shape[0] <= 960 / 32 for piece in reads)
    # No glyph was cut in two: the pieces hold exactly the 60 there are.
    assert text == "字" * 60 and len(rivals) == 60
    assert score == pytest.approx(0.9)


def test_a_line_within_reach_is_read_whole():
    pytest.importorskip("cv2")
    crop = _bars([(30, 10)] * 20)
    reads: list[np.ndarray] = []
    text, _, _ = _cutting_backend(reads)._read_line(crop)
    assert len(reads) == 1 and reads[0].shape == crop.shape
    assert text == "字" * 20


def test_without_its_models_meiki_falls_back_to_the_default_pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JITENRT_RESOURCE_ROOT", str(tmp_path / "resources"))
    config = Config(tmp_path / "config.json")
    config.set("ocr.backend", "meiki", save=False)
    chosen = []

    class Stand_in:
        def __init__(self, _config):
            chosen.append(type(self).__name__)

    monkeypatch.setattr("jitenrt.ocr._manga_backend", lambda _config: (_ for _ in ()).throw(OcrUnavailable("no model")))
    monkeypatch.setattr("jitenrt.ocr.PaddleOcrBackend", Stand_in)
    engine = OcrEngine(config)
    assert isinstance(engine.load(), Stand_in)


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    if missing_model_files():
        pytest.skip("MeikiOCR models are not on this machine")
    config = Config(tmp_path_factory.mktemp("config") / "config.json")
    config.set("ocr.backend", "meiki", save=False)
    engine = OcrEngine(config)
    from jitenrt.meiki import MeikiBackend

    assert isinstance(engine.load(), MeikiBackend)
    return engine


def _lines(engine, name):
    from PIL import Image

    with Image.open(frame_path(name)) as image:
        return [region.text for region in engine.recognize(image.convert("RGB"))]


@pytest.mark.parametrize(
    "name, key",
    [
        # The 25:1 line read whole, not in squashed pieces.
        ("game_dialogue.png", "long_line"),
        ("game_hud.png", "dialogue"),
        ("vn_strokes_1.png", "line_start"),
    ],
)
def test_real_lines_read_exactly(engine, name, key):
    assert frame_text(name, key) in _lines(engine, name)


@pytest.mark.parametrize(
    "name",
    # 62 characters: read whole; ten characters were lost, and hovering one looked up its neighbour.
    ["game_long_line_1.png", "game_long_line_2.png"],
)
def test_long_lines_read_in_pieces_lose_no_characters(engine, name):
    assert frame_text(name, "line") in _lines(engine, name)


def test_the_continue_arrow_and_hud_are_not_read_as_dialogue(engine):
    lines = _lines(engine, "game_hud.png")
    assert not any(line.isascii() for line in lines), lines


def test_a_peek_gets_the_whole_page_in_one_report(engine):
    from PIL import Image

    path = frame_path("game_page.png")
    reports = []
    with Image.open(path) as image:
        final = engine.recognize_progressively(image.convert("RGB"), on_progress=reports.append)
    assert reports == [final]
    assert frame_text("game_page.png", "dialogue") in [region.text for region in final]
