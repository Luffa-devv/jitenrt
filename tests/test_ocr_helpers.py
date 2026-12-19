from __future__ import annotations

import numpy as np
import threading
import time
from collections import OrderedDict
from unittest.mock import patch

from jitenrt.ocr import (
    _TileDetection,
    OcrEngine,
    _box_overlap,
    _deduplicate_boxes,
    _expand_box,
    _japanese_text_quality,
    _looks_like_dark_scene_text,
    _merge_adjacent_regions,
    _repair_contextual_ocr_confusions,
    _reconstruct_tile_seams,
    _rescue_strip,
    _rescued_line,
    _seam_orphans,
    _select_recognition_result,
    _tile_origins,
)
from jitenrt.models import Point, TextRegion


def _box(left: float, top: float, right: float, bottom: float) -> np.ndarray:
    return np.asarray(
        [[left, top], [right, top], [right, bottom], [left, bottom]],
        dtype=np.float32,
    )


def _region(left, top, right, bottom, text, confidence=0.95, vertical=False):
    return TextRegion(
        polygon=(
            Point(left, top),
            Point(right, top),
            Point(right, bottom),
            Point(left, bottom),
        ),
        text=text,
        confidence=confidence,
        vertical=vertical,
    )


def test_native_resolution_tiles_cover_large_images():
    assert _tile_origins(800, 960, 96) == (0,)
    assert _tile_origins(2048, 960, 96) == (0, 864, 1728)


def test_overlapping_tile_detections_are_deduplicated():
    first = _box(100, 100, 300, 150)
    duplicate = _box(102, 101, 302, 151)
    separate = _box(400, 100, 500, 150)
    iou, contained = _box_overlap(first, duplicate)

    assert iou > 0.9
    assert contained > 0.9
    assert len(_deduplicate_boxes([first, duplicate, separate])) == 2


def test_gameplay_lines_clipped_at_960_pixel_seam_are_reconstructed():
    first_tile = (0, 864, 960, 1440)
    second_tile = (864, 864, 1824, 1440)
    detections = [
        _TileDetection(_box(813, 1066, 958, 1107), first_tile),
        _TileDetection(_box(869, 1069, 1306, 1108), second_tile),
        _TileDetection(_box(1340, 1070, 1645, 1106), second_tile),
    ]

    reconstructed = _reconstruct_tile_seams(detections)
    bounds = sorted(
        tuple(round(value) for value in (
            np.min(box[:, 0]),
            np.min(box[:, 1]),
            np.max(box[:, 0]),
            np.max(box[:, 1]),
        ))
        for box in reconstructed
    )

    assert bounds == [(813, 1066, 1306, 1108), (1340, 1070, 1645, 1106)]


def test_complete_backlog_line_is_not_changed_by_seam_reconstruction():
    complete = _box(935, 955, 1762, 991)

    reconstructed = _reconstruct_tile_seams(
        [_TileDetection(complete, (864, 0, 1824, 960))]
    )

    assert len(reconstructed) == 1
    assert np.array_equal(reconstructed[0], complete)


def _rounded_bounds(boxes):
    return sorted(
        tuple(round(value) for value in (
            np.min(box[:, 0]),
            np.min(box[:, 1]),
            np.max(box[:, 0]),
            np.max(box[:, 1]),
        ))
        for box in boxes
    )


_LEFT_TILE = (0, 864, 960, 1440)
_RIGHT_TILE = (864, 864, 1824, 1440)


def test_seam_fragment_starting_inside_its_tile_is_reconstructed():
    """The right tile's box starts 21 px inside its tile; the two still join."""

    detections = [
        _TileDetection(_box(576, 1314, 951, 1364), _LEFT_TILE),
        _TileDetection(_box(885, 1315, 1388, 1362), _RIGHT_TILE),
    ]

    assert _rounded_bounds(_reconstruct_tile_seams(detections)) == [
        (576, 1314, 1388, 1364)
    ]


def test_seam_fragment_ending_short_of_its_tile_is_reconstructed():
    """The left tile's box stops before a clipped 、; the two still join."""

    detections = [
        _TileDetection(_box(622, 1242, 942, 1285), _LEFT_TILE),
        _TileDetection(_box(864, 1238, 976, 1290), _RIGHT_TILE),
        _TileDetection(_box(993, 1238, 1525, 1287), _RIGHT_TILE),
    ]

    assert _rounded_bounds(_reconstruct_tile_seams(detections)) == [
        (622, 1238, 976, 1290),
        (993, 1238, 1525, 1287),
    ]


def test_lines_meeting_at_a_seam_without_overlapping_stay_separate():
    detections = [
        _TileDetection(_box(700, 1000, 950, 1040), _LEFT_TILE),
        _TileDetection(_box(980, 1000, 1300, 1040), _RIGHT_TILE),
    ]

    assert _rounded_bounds(_reconstruct_tile_seams(detections)) == [
        (700, 1000, 950, 1040),
        (980, 1000, 1300, 1040),
    ]


def test_line_the_neighbouring_tile_missed_is_an_orphan():
    """Only the left tile found the line, ending 19 px (within a line height) of its edge."""

    orphan = _TileDetection(_box(653, 1171, 941, 1207), _LEFT_TILE)

    assert _seam_orphans([orphan], 2560) == [(orphan, "right")]
    assert _rescue_strip(orphan, "right", 960, 2560, 1440) == (720, 1135, 1680, 1243)


def test_lines_a_neighbouring_tile_continued_are_not_orphans():
    joined = [  # already reconstructed across the seam
        _TileDetection(_box(579, 1166, 955, 1209), _LEFT_TILE),
        _TileDetection(_box(867, 1166, 1246, 1209), _RIGHT_TILE),
    ]
    covered = [  # the right tile saw only a sliver of the line
        _TileDetection(_box(800, 1155, 931, 1203), _LEFT_TILE),
        _TileDetection(_box(874, 1163, 927, 1193), _RIGHT_TILE),
    ]
    far = [_TileDetection(_box(600, 1000, 800, 1040), _LEFT_TILE)]
    frame_edge = [_TileDetection(_box(2300, 1000, 2550, 1040), (1728, 864, 2560, 1440))]

    for detections in (joined, covered, far, frame_edge):
        assert _seam_orphans(detections, 2560) == []


def test_rescue_strip_extends_an_orphan_across_the_seam():
    orphan = _TileDetection(_box(653, 1171, 941, 1207), _LEFT_TILE)

    rescued = _rescued_line(orphan, "right", [_box(726, 1166, 1500, 1210)])

    assert _rounded_bounds(rescued) == [(653, 1166, 1500, 1210)]


def test_rescue_strip_that_finds_no_continuation_changes_nothing():
    """A line ending 46 px before the seam really ends there."""

    orphan = _TileDetection(_box(673, 237, 914, 289), (0, 0, 960, 960))

    assert _rescued_line(
        orphan, "right", [_box(755, 238, 915, 285), _box(730, 188, 804, 209)]
    ) == []


def test_missed_seam_line_is_redetected_in_a_band():
    from jitenrt.ocr import PaddleOcrBackend

    responses = {
        _LEFT_TILE: [_box(653, 1171, 941, 1207)],
        (720, 1135, 1680, 1243): [_box(726, 1166, 1500, 1210)],
    }
    requested = []

    def detect_tile(_image, *bounds):
        requested.append(bounds)
        return [box.copy() for box in responses.get(bounds, [])]

    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend._tile_size = 960
    backend._tile_overlap = 96
    backend._detect_tile = detect_tile
    image = np.zeros((1440, 2560, 3), dtype=np.uint8)

    assert _rounded_bounds(backend._detect_boxes(image)) == [(653, 1166, 1500, 1210)]
    assert requested[-1] == (720, 1135, 1680, 1243)

    # The same frame with the line already joined across the seam is left as
    # the tiles found it, without a second detector pass.
    responses[_RIGHT_TILE] = [_box(867, 1170, 1500, 1208)]
    requested.clear()

    assert _rounded_bounds(backend._detect_boxes(image)) == [(653, 1170, 1500, 1208)]
    assert (720, 1135, 1680, 1243) not in requested


def test_source_crop_expansion_preserves_pixels_outside_detector_box():
    expanded = _expand_box(_box(10, 20, 100, 60), 200, 100, 6)

    assert np.allclose(expanded, _box(4, 14, 106, 66))


def test_japanese_quality_rejects_mixed_latin_false_positive():
    assert _japanese_text_quality("可能") == (2, 1.0)
    assert _japanese_text_quality("可能：") == (2, 1.0)
    count, ratio = _japanese_text_quality("一Jpython")
    assert count == 1
    assert ratio < 0.5
    assert _japanese_text_quality("・") == (0, 0.0)


def test_dark_scene_text_detection_skips_light_documents():
    scene = np.full((30, 120, 3), 24, dtype=np.uint8)
    scene[9:20, 12:108] = 245
    document = np.full((30, 120, 3), 248, dtype=np.uint8)
    document[9:20, 12:108] = 20

    assert _looks_like_dark_scene_text(scene)
    assert not _looks_like_dark_scene_text(document)


def test_adjacent_kanji_kana_fragments_merge_into_one_lookup_region():
    regions = [
        _region(8, 4, 92, 45, "引っ"),
        _region(103, 3, 196, 46, "掛かる"),
    ]

    merged = _merge_adjacent_regions(regions)

    assert len(merged) == 1
    assert merged[0].text == "引っ掛かる"
    assert merged[0].bounds == (8, 3, 196, 46)


def test_dense_single_character_fragments_merge_but_separate_lines_do_not():
    first_line = [
        _region(index * 27, 0, index * 27 + 25, 30, character)
        for index, character in enumerate("を凄いと思")
    ]
    second_line = _region(0, 42, 52, 72, "別行")

    merged = _merge_adjacent_regions([*first_line, second_line])

    assert [region.text for region in merged] == ["を凄いと思", "別行"]


def test_ocr_model_is_loaded_only_once_across_concurrent_requests():
    class FakeConfig:
        def get(self, key, default=None):
            return "paddle" if key == "ocr.backend" else default

    class FakeBackend:
        name = "fake"
        created = 0
        counter_lock = threading.Lock()

        def __init__(self, _config):
            with self.counter_lock:
                type(self).created += 1
            time.sleep(0.02)

        def recognize(self, _image):
            return ()

    engine = OcrEngine(FakeConfig())
    results = []
    with patch("jitenrt.ocr.PaddleOcrBackend", FakeBackend):
        workers = [threading.Thread(target=lambda: results.append(engine.load())) for _ in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    assert FakeBackend.created == 1
    assert len({id(result) for result in results}) == 1


def test_unchanged_tiles_reuse_detection_results():
    from jitenrt.ocr import PaddleOcrBackend

    class FakeDetector:
        calls = 0

        def __call__(self, _image):
            self.calls += 1
            return [_box(2, 2, 20, 10)], None

    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend._tile_size = 960
    backend._tile_overlap = 96
    backend._detector = FakeDetector()
    backend._detection_cache = OrderedDict()
    backend._detection_cache_limit = 4
    image = np.zeros((80, 100, 3), dtype=np.uint8)

    assert len(backend._detect_boxes(image)) == 1
    assert len(backend._detect_boxes(image.copy())) == 1
    assert backend._detector.calls == 1

    image[0, 0, 0] = 1
    backend._detect_boxes(image)
    assert backend._detector.calls == 2


def test_unchanged_text_crops_reuse_recognition_results():
    from jitenrt.ocr import PaddleOcrBackend

    class FakeCv2:
        BORDER_REPLICATE = 1
        ROTATE_90_CLOCKWISE = 2
        ROTATE_90_COUNTERCLOCKWISE = 3

        @staticmethod
        def copyMakeBorder(image, top, bottom, left, right, _border):
            return np.pad(image, ((top, bottom), (left, right), (0, 0)), mode="edge")

        @staticmethod
        def rotate(image, direction):
            return np.rot90(image, -1 if direction == 2 else 1).copy()

    class FakeRecognizer:
        calls = 0

        def __call__(self, images):
            self.calls += 1
            return [("日本語", 0.98) for _image in images], None

    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend.cv2 = FakeCv2()
    backend._crop = lambda image, _box: image[:12, :40].copy()
    backend._recognizer = FakeRecognizer()
    backend._recognition_cache = OrderedDict()
    backend._recognition_cache_limit = 8
    image = np.zeros((20, 60, 3), dtype=np.uint8)
    box = _box(0, 0, 40, 12)

    assert backend._recognize_boxes(image, [box])[0][:2] == ("日本語", 0.98)
    assert backend._recognize_boxes(image.copy(), [box])[0][:2] == ("日本語", 0.98)
    assert backend._recognizer.calls == 1

    image[0, 0, 0] = 1
    backend._recognize_boxes(image, [box])
    assert backend._recognizer.calls == 2


def test_dark_scene_text_uses_multi_view_consensus_before_confidence():
    from jitenrt.ocr import PaddleOcrBackend

    class FakeCv2:
        BORDER_REPLICATE = 1
        ROTATE_90_CLOCKWISE = 2
        ROTATE_90_COUNTERCLOCKWISE = 3
        COLOR_BGR2GRAY = 4
        COLOR_GRAY2BGR = 5
        THRESH_BINARY = 6

        @staticmethod
        def copyMakeBorder(image, top, bottom, left, right, _border):
            return np.pad(image, ((top, bottom), (left, right), (0, 0)), mode="edge")

        @staticmethod
        def rotate(image, direction):
            return np.rot90(image, -1 if direction == 2 else 1).copy()

        @staticmethod
        def cvtColor(image, conversion):
            if conversion == FakeCv2.COLOR_BGR2GRAY:
                return np.mean(image[..., :3], axis=2).astype(np.uint8)
            return np.repeat(image[..., None], 3, axis=2)

        @staticmethod
        def threshold(image, threshold, maximum, _mode):
            return threshold, np.where(image > threshold, maximum, 0).astype(np.uint8)

        @staticmethod
        def bitwise_not(image):
            return 255 - image

    class FakeRecognizer:
        images_seen = 0

        def __call__(self, images):
            self.images_seen = len(images)
            return [
                ("絶減", 0.9975),
                ("絶滅", 0.9791),
                ("絶滅", 0.9891),
            ], None

    crop = np.full((20, 80, 3), 24, dtype=np.uint8)
    crop[7:14, 8:72] = 245
    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend.cv2 = FakeCv2()
    backend._crop = lambda _image, _box: crop.copy()
    backend._recognizer = FakeRecognizer()
    backend._recognition_cache = OrderedDict()
    backend._recognition_cache_limit = 8
    backend._scene_text_fallback = True
    backend._scene_text_secondary_threshold = 160
    backend._scene_text_threshold = 180

    recognized = backend._recognize_boxes(crop, [_box(0, 0, 80, 20)])

    assert recognized[0][:2] == ("絶滅", 0.9891)
    assert backend._recognizer.images_seen == 3


def test_scene_consensus_and_radical_loss_repairs_are_contextual():
    assert _select_recognition_result(
        [("絶減", 0.9975), ("絶滅", 0.9791), ("絶滅", 0.9891)]
    ) == ("絶滅", 0.9891)
    assert _repair_contextual_ocr_confusions("を妻いと思う") == "を凄いと思う"
    assert _repair_contextual_ocr_confusions("渡いと思う") == "凄いと思う"
    assert _repair_contextual_ocr_confusions("私はまた・っ掛かりを感じた") == (
        "私はまた引っ掛かりを感じた"
    )
    assert _repair_contextual_ocr_confusions("妻と川を渡る") == "妻と川を渡る"


def _horizontal_region(text, left, right, top=0.0, bottom=40.0, confidence=0.95):
    return TextRegion(
        polygon=(
            Point(left, top),
            Point(right, top),
            Point(right, bottom),
            Point(left, bottom),
        ),
        text=text,
        confidence=confidence,
    )


def test_overlapping_boxes_do_not_duplicate_their_shared_text():
    """Two detector boxes sharing pixels both read the same characters."""

    first = _horizontal_region("夜道を走って、", 678, 936)
    second = _horizontal_region("って、遠くの海まで行ってしまいたくなる。", 864, 1660)
    merged = _merge_adjacent_regions([first, second])
    assert len(merged) == 1
    assert merged[0].text == "夜道を走って、遠くの海まで行ってしまいたくなる。"


def test_repetition_inside_one_box_is_preserved():
    """Deliberate repetition must survive: it never spans an overlap."""

    single = _horizontal_region("まって、まって、まってまってまって。", 670, 1300)
    merged = _merge_adjacent_regions([single])
    assert merged[0].text == "まって、まって、まってまってまって。"


def test_abutting_boxes_keep_repeated_text_across_the_join():
    """Without a pixel overlap there is nothing double-counted to remove."""

    first = _horizontal_region("あるときは", 100, 300)
    second = _horizontal_region("あるときは", 300, 500)
    merged = _merge_adjacent_regions([first, second])
    assert merged[0].text == "あるときはあるときは"


def test_ocr_caches_are_strictly_bounded():
    from jitenrt.ocr import _cache_put

    cache = OrderedDict()
    _cache_put(cache, b"first", "one", 2)
    _cache_put(cache, b"second", "two", 2)
    _cache_put(cache, b"third", "three", 2)

    assert list(cache) == [b"second", b"third"]


def test_a_spelled_out_ellipsis_collapses_to_its_glyphs():
    """Six dot characters where the line shows two glyphs skews every cell."""

    from jitenrt.ocr import normalize_punctuation_runs

    assert normalize_punctuation_runs("ますね．．．．．．やれやれ") == "ますね……やれやれ"
    assert normalize_punctuation_runs("あ．．．い") == "あ…い"
    # Fewer than three dots is not an ellipsis and is left alone.
    assert normalize_punctuation_runs("あ．．い") == "あ．．い"
    assert normalize_punctuation_runs("１．５倍") == "１．５倍"
