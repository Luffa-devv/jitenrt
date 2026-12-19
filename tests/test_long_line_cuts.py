"""Long lines on real frames, read in pieces cut between glyphs.
Skips where a frame or the MangaOCR model is missing."""

from __future__ import annotations

import pytest
from real_frames import frame_path, frame_text


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    from jitenrt.config import Config
    from jitenrt.mangaocr import missing_model_files
    from jitenrt.ocr import OcrEngine

    if missing_model_files():
        pytest.skip("MangaOCR model is not prepared on this machine")
    # The defaults under test, not whatever the developer's own config holds.
    config = Config(tmp_path_factory.mktemp("config") / "config.json")
    try:
        engine = OcrEngine(config)
        engine.load()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"OCR unavailable: {exc}")
    return engine


def _lines(engine, name):
    from PIL import Image

    with Image.open(frame_path(name)) as image:
        return [region.text for region in engine.recognize(image.convert("RGB"))]


def test_a_long_dialogue_line_reads_exactly(engine):
    assert frame_text("game_dialogue.png", "long_line") in _lines(engine, "game_dialogue.png")


@pytest.mark.parametrize(
    "name, key",
    [
        ("vn_strokes_1.png", "name_line"),
        ("vn_strokes_1.png", "line"),
        ("vn_strokes_3.png", "line"),
        ("vn_strokes_2.png", "line"),
    ],
)
def test_no_stroke_is_read_as_a_character_of_its_own(engine, name, key):
    assert frame_text(name, key) in _lines(engine, name)
