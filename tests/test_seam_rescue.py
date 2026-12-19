"""Seam rescue end to end on a real frame, with and without a live region; the
individual rules are tested in test_ocr_helpers.py."""

from __future__ import annotations

import numpy as np
import pytest
from real_frames import frame_path, frame_text

DIALOGUE_ROW = (1150, 1180)  # top edge of the line's box


@pytest.fixture(scope="module")
def frame_and_engine():
    path = frame_path("vn_seam.png")
    from PIL import Image

    from jitenrt.config import Config
    from jitenrt.ocr import OcrEngine

    # Tile seams belong to PaddleOCR detection, so not MeikiOCR, the default.
    config = Config()
    config.set("ocr.backend", "auto", save=False)
    try:
        engine = OcrEngine(config)
        engine.load()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"OCR unavailable: {exc}")
    return Image.open(path).convert("RGB"), engine


@pytest.mark.parametrize("region", [None, (282, 892, 2443, 1387)])
def test_the_real_frame_detects_the_whole_line(frame_and_engine, region):
    image, engine = frame_and_engine
    backend = engine.backend
    backend._detection_cache.clear()

    boxes = backend._detect_boxes(backend._bgr(image), None, region)
    dialogue = [box for box in boxes if DIALOGUE_ROW[0] < box[:, 1].min() < DIALOGUE_ROW[1]]

    assert len(dialogue) == 1
    assert np.asarray(dialogue[0])[:, 0].max() > 1450, "the line runs to about x 1500"


def test_the_real_frame_reads_the_whole_line(frame_and_engine):
    image, engine = frame_and_engine
    engine.backend._detection_cache.clear()
    engine.backend._recognition_cache.clear()

    ending = frame_text("vn_seam.png", "line_end")
    texts = [region.text for region in engine.recognize_progressively(image)]

    assert any(text.endswith(ending) for text in texts), texts
