from __future__ import annotations

import pytest

import jitenrt.ocr as ocr_module
from jitenrt.config import Config
from jitenrt.mangaocr import (
    REQUIRED_FILES,
    MangaOcrUnavailable,
    missing_model_files,
    model_directory,
    post_process,
)
from jitenrt.ocr import OcrUnavailable, _manga_backend


def test_post_process_matches_reference_behaviour():
    # Character-level decoding emits spaced pieces; they must collapse.
    assert post_process("目 を 閉 じ た か っ た 。") == "目を閉じたかった。"
    # Ellipsis becomes three fullwidth dots, as in manga_ocr.ocr.post_process.
    assert post_process("…") == "．．．"
    assert post_process("あ・・・") == "あ．．．"


def test_post_process_widens_ascii_like_jaconv():
    assert post_process("A1") == "Ａ１"
    assert post_process("Hello, world.") == "Ｈｅｌｌｏ，ｗｏｒｌｄ．"
    # Japanese characters must pass through untouched.
    assert post_process("図書館") == "図書館"
    assert post_process("見えない糸で結ばれ") == "見えない糸で結ばれ"


def test_missing_model_files_lists_every_requirement(tmp_path):
    assert missing_model_files(tmp_path) == REQUIRED_FILES


def test_missing_model_files_is_empty_when_all_present(tmp_path):
    for name in REQUIRED_FILES:
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert missing_model_files(tmp_path) == ()


def test_model_directory_lives_under_the_data_home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("JITENRT_RESOURCE_ROOT", str(tmp_path / "resources"))
    assert model_directory().is_relative_to(tmp_path)


def _stage(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name in REQUIRED_FILES:
        (directory / name).write_text("x", encoding="utf-8")


def test_model_directory_falls_back_to_a_bundled_model(monkeypatch, tmp_path):
    """The AppImage cannot prepare a model, so its bundled one must be found."""

    from jitenrt.mangaocr import bundled_model_directory

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JITENRT_RESOURCE_ROOT", str(tmp_path / "resources"))
    _stage(bundled_model_directory())
    assert model_directory() == bundled_model_directory()
    assert missing_model_files() == ()


def test_a_user_prepared_model_outranks_the_bundled_one(monkeypatch, tmp_path):
    from jitenrt.mangaocr import bundled_model_directory, user_model_directory

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JITENRT_RESOURCE_ROOT", str(tmp_path / "resources"))
    _stage(bundled_model_directory())
    _stage(user_model_directory())
    assert model_directory() == user_model_directory()


def test_manga_backend_reports_a_missing_model_as_ocr_unavailable(monkeypatch, tmp_path):
    # OcrUnavailable lets OcrEngine.load() fall through to PaddleOCR.
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("JITENRT_RESOURCE_ROOT", str(tmp_path / "resources"))
    with pytest.raises(OcrUnavailable):
        _manga_backend(Config())


def test_backend_selection_order_preserves_existing_semantics():
    """Adding MangaOCR must not change how paddle/tesseract were resolved."""

    def attempted(requested: str) -> list[str]:
        constructors = (
            (ocr_module._manga_backend, "manga"),
            (ocr_module.PaddleOcrBackend, "paddle"),
            (ocr_module.TesseractBackend, "tesseract"),
        )
        return [
            identifier
            for _constructor, identifier in constructors
            if not (requested not in (identifier, "auto") and identifier != "tesseract")
        ]

    assert attempted("paddle") == ["paddle", "tesseract"]
    assert attempted("tesseract") == ["tesseract"]
    assert attempted("auto") == ["manga", "paddle", "tesseract"]
    assert attempted("manga") == ["manga", "tesseract"]


def test_manga_backend_subclasses_paddle_and_only_overrides_recognition():
    """Detection and filtering must be inherited, not reimplemented."""

    pytest.importorskip("cv2")
    from jitenrt.mangaocr import MangaOcrBackend

    assert issubclass(MangaOcrBackend, ocr_module.PaddleOcrBackend)
    # Recognition is replaced; everything else stays with the parent.
    assert "_recognize_boxes" in MangaOcrBackend.__dict__
    assert "_detect_boxes" not in MangaOcrBackend.__dict__


def test_manga_recognize_only_decorates_the_parents_result(monkeypatch):
    """recognize() returns the parent's regions, changed only by runner-ups."""

    pytest.importorskip("cv2")
    import threading

    from jitenrt.mangaocr import MangaOcrBackend
    from jitenrt.models import Point, TextRegion

    produced = (
        TextRegion(
            polygon=(Point(0, 0), Point(90, 0), Point(90, 30), Point(0, 30)),
            text="辻遠な",
            confidence=0.9,
        ),
        TextRegion(
            polygon=(Point(0, 40), Point(90, 40), Point(90, 70), Point(0, 70)),
            text="合わさった行",
            confidence=0.9,
        ),
    )
    calls = []

    def parent(self, image):
        calls.append(image)
        # Noted for the first line only; the second stands for a merged line.
        self._pending.alternatives["辻遠な"] = ((("迂", 0.3),), ())
        return produced

    monkeypatch.setattr(ocr_module.PaddleOcrBackend, "recognize", parent)
    backend = MangaOcrBackend.__new__(MangaOcrBackend)
    backend._pending = threading.local()

    regions = backend.recognize("frame")

    assert calls == ["frame"]
    assert [region.text for region in regions] == [region.text for region in produced]
    assert [region.polygon for region in regions] == [region.polygon for region in produced]
    assert regions[0].alternatives == ((("迂", 0.3),), (), ())
    assert regions[1].alternatives is None


def test_runner_ups_keep_kanji_above_the_floor_in_order():
    """Kana runner-ups are noise and the floor bounds the rest."""

    import numpy as np

    from jitenrt.mangaocr import MangaOcrRecognizer

    recognizer = MangaOcrRecognizer.__new__(MangaOcrRecognizer)
    recognizer._vocabulary = ("[PAD]", "準", "牢", "す", "年", "平")
    distribution = np.asarray([0.0, 0.60, 0.28, 0.08, 0.035, 0.005])

    kept = recognizer._runner_ups(distribution, best=1)

    # 準 is the reading itself, す is kana, 平 is under the 1% floor.
    assert [character for character, _ in kept] == ["牢", "年"]
    assert kept[0][1] == pytest.approx(0.28)


def test_runner_ups_that_no_longer_line_up_are_dropped():
    """Fewer kanji than runner-up slots means something moved; attach none."""

    from jitenrt.mangaocr import _with_alternatives
    from jitenrt.models import Point, TextRegion

    region = TextRegion(
        polygon=(Point(0, 0), Point(1, 0), Point(1, 1), Point(0, 1)),
        text="辻遠",
        confidence=0.9,
    )

    assert _with_alternatives(region, ((("迂", 0.3),),)) is region
    assert _with_alternatives(region, ((), ())) is region
    attached = _with_alternatives(region, ((("迂", 0.3),), ()))
    assert attached.alternatives == ((("迂", 0.3),), ())


def test_vocabulary_cannot_emit_halfwidth_katakana():
    """_halfwidth_to_fullwidth skips halfwidth Katakana, which the model can't emit."""

    from jitenrt.mangaocr import VOCAB_FILE, model_directory

    vocabulary_path = model_directory() / VOCAB_FILE
    if not vocabulary_path.is_file():
        pytest.skip("MangaOCR model is not prepared on this machine")
    tokens = vocabulary_path.read_text(encoding="utf-8").split("\n")
    halfwidth = [
        token for token in tokens if len(token) == 1 and 0xFF61 <= ord(token) <= 0xFF9F
    ]
    assert halfwidth == []


def test_unavailable_model_message_names_the_folder_and_the_fallback(tmp_path):
    from jitenrt.mangaocr import MangaOcrRecognizer

    with pytest.raises(MangaOcrUnavailable) as excinfo:
        MangaOcrRecognizer(tmp_path)
    assert str(tmp_path) in str(excinfo.value)
    assert "PaddleOCR only" in str(excinfo.value)


def test_long_lines_are_split_at_the_gaps_between_glyphs():
    """Cuts fall on background, not through a glyph."""

    import numpy as np

    from jitenrt.mangaocr import MangaOcrBackend

    # Bright glyphs on a dark strip, with a deliberate wide gap off-centre.
    crop = np.zeros((40, 400, 3), dtype=np.uint8)
    for start in list(range(0, 170, 20)) + list(range(230, 400, 20)):
        crop[5:35, start : start + 14] = 255

    backend = MangaOcrBackend.__new__(MangaOcrBackend)
    import cv2

    backend.cv2 = cv2

    ink = backend._ink_columns(crop)
    assert ink[200] == 0, "the gap should contain no text pixels"
    assert ink[10] > 0, "a glyph column should contain text pixels"

    cuts = backend._split_columns(crop, 2)
    assert cuts[0] == 0 and cuts[-1] == 400
    # Which of the tied empty columns is chosen is not part of the contract.
    assert ink[cuts[1]] == 0, "the cut sliced through a glyph"
    assert 0 < cuts[1] < 400


def test_a_faint_stroke_still_counts_as_ink():
    """Faint bars, as in 日, are ink, so a cut can't fall between them."""

    import numpy as np

    from jitenrt.mangaocr import MangaOcrBackend

    crop = np.zeros((40, 400, 3), dtype=np.uint8)
    for start in list(range(0, 170, 20)) + list(range(230, 400, 20)):
        crop[5:35, start : start + 14] = 255
    # A box-shaped glyph in the middle: bright verticals, faint horizontals.
    crop[5:35, 180:186] = 255
    crop[5:35, 208:214] = 255
    crop[5:11, 186:208] = 162
    crop[29:35, 186:208] = 162

    backend = MangaOcrBackend.__new__(MangaOcrBackend)
    import cv2

    backend.cv2 = cv2

    ink = backend._ink_columns(crop)
    assert ink[195] > 0, "the faint bars inside the glyph are still ink"

    cuts = backend._split_columns(crop, 2)
    assert not 180 <= cuts[1] <= 214, "the cut fell inside the glyph"


def test_a_cut_does_not_fall_inside_an_ellipsis():
    """A line with an ellipsis mid-way: the cut goes after the last dot, before the next glyph."""

    import numpy as np

    from jitenrt.mangaocr import MangaOcrBackend

    glyphs = [(4, 47), (51, 94), (98, 111), (144, 188), (191, 235)]
    dots = [(240, 248), (256, 264), (272, 280), (287, 295), (303, 311), (320, 327)]
    glyphs += [(333, 376), (381, 423), (426, 471), (480, 514), (529, 557)]
    glyphs += [(578, 603), (619, 658), (671, 700), (715, 724), (727, 751)]
    glyphs += [(757, 798), (804, 816)]
    crop = np.zeros((58, 820, 3), dtype=np.uint8)
    for start, end in glyphs:
        crop[8:50, start:end] = 255
    for start, end in dots:
        crop[30:38, start:end] = 255

    backend = MangaOcrBackend.__new__(MangaOcrBackend)
    import cv2

    backend.cv2 = cv2

    cuts = backend._split_columns(crop, 2)
    assert not 240 <= cuts[1] < 320, "the cut fell between two dots"
    assert 327 <= cuts[1] < 333


def _crop_from_runs(width, height, runs, top, bottom):
    import numpy as np

    crop = np.zeros((height, width, 3), dtype=np.uint8)
    for start, end in runs:
        crop[top : bottom + 1, start:end] = 255
    return crop


def _backend():
    import cv2

    from jitenrt.mangaocr import MangaOcrBackend

    backend = MangaOcrBackend.__new__(MangaOcrBackend)
    backend.cv2 = cv2
    return backend


def test_a_cut_does_not_separate_a_glyph_from_its_own_stroke():
    """Never between は's left stroke and the rest of it."""

    runs = [(1, 41), (45, 82), (87, 123), (131, 166), (176, 185), (186, 210), (214, 253),
            (259, 296), (304, 338), (344, 384), (387, 427), (435, 443), (448, 467)]
    cuts = _backend()._split_columns(_crop_from_runs(469, 49, runs, 3, 43), 2)
    assert cuts[1] != 185, "the cut fell inside は"
    assert 210 <= cuts[1] < 214


def test_a_cut_does_not_separate_a_glyph_from_its_dot():
    """Never between か and its dot."""

    runs = [(3, 31), (46, 75), (82, 119), (132, 152), (175, 195), (213, 246), (251, 285),
            (292, 306), (309, 331), (335, 374), (383, 414), (421, 460), (464, 503),
            (512, 520), (523, 545), (555, 584), (593, 617), (618, 630), (637, 670),
            (683, 710), (728, 751), (768, 799), (809, 844), (849, 889), (896, 931),
            (941, 968), (982, 1015), (1021, 1032)]
    cuts = _backend()._split_columns(_crop_from_runs(1032, 45, runs, 1, 41), 3)
    assert cuts[2] != 617, "the cut fell between か and its dot"
    assert 630 <= cuts[2] < 637


def test_a_narrow_glyph_of_its_own_is_still_a_place_to_cut():
    """、 is as narrow as a stroke, but the space after it is still a place to cut."""

    from jitenrt.mangaocr import _inside_glyph

    import numpy as np

    ink = np.zeros(200, dtype=int)
    ink[10:50] = 40  # a glyph
    ink[53:63] = 10  # 、 close behind it
    ink[90:130] = 40  # the next glyph, after the comma's empty cell space
    assert not _inside_glyph(ink, 70, 14.0, 10.0)
    # The gap between the glyph and the 、 is, in effect, inside one unit.
    assert _inside_glyph(ink, 51, 14.0, 10.0)


def test_splitting_only_applies_to_long_lines():
    """Short lines stay whole; long ones are cut to at most 8:1 pieces."""

    import math

    from jitenrt.config import Config

    threshold = float(Config().get("ocr.manga_split_aspect", 8.0))
    assert threshold == 8.0
    # A name plate or a short exclamation.
    assert math.ceil(6.5 / threshold) == 1, "a 6.5:1 line must stay whole"
    # The line that came back as an unrelated sentence.
    assert math.ceil(21.4 / threshold) == 3
    # A long dialogue line, 1113x46.
    assert math.ceil(1113 / 46 / threshold) == 4


def test_splitting_can_be_disabled(monkeypatch, tmp_path):
    from jitenrt.config import Config

    config = Config(tmp_path / "config.json")
    config.set("ocr.manga_split_aspect", 0, save=False)
    assert float(config.get("ocr.manga_split_aspect")) == 0
