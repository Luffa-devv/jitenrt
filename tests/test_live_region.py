from __future__ import annotations

from collections import OrderedDict

import numpy as np
import pytest
from real_frames import frame_path

from jitenrt.cli import main
from jitenrt.config import Config
from jitenrt.live import REGION_DELAY_SECONDS, live_region, region_delay, region_setting
from jitenrt.ocr import PaddleOcrBackend, _region_spans, tiles_touching

FRAME = (2560, 1440)


def test_a_saved_region_applies_to_frames_of_its_size_only(tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("live.region", region_setting((400, 1000, 2100, 1400), FRAME))

    assert live_region(config, FRAME) == (400, 1000, 2100, 1400)
    assert live_region(config, (1920, 1080)) is None


def test_missing_or_malformed_regions_mean_the_whole_frame(tmp_path):
    config = Config(tmp_path / "config.json")
    assert live_region(config, FRAME) is None
    for broken in (
        {"box": [1, 2, 3], "frame": [2560, 1440]},
        {"box": ["a", 0, 10, 10], "frame": [2560, 1440]},
        {"box": [500, 500, 400, 600], "frame": [2560, 1440]},  # right < left
        {"frame": [2560, 1440]},
        [400, 1000, 2100, 1400],
    ):
        config.set("live.region", broken)
        assert live_region(config, FRAME) is None, broken


def test_tiles_touching_counts_the_detector_grid():
    assert tiles_touching(FRAME, (0, 0, 2560, 1440), 960, 96) == (6, 6)
    assert tiles_touching(FRAME, (400, 1000, 2100, 1400), 960, 96) == (3, 6)
    # The box the user drew in the live test: its top dips into the row
    # overlap (864-960), which the lower row sees whole, so it costs nothing.
    assert tiles_touching(FRAME, (282, 892, 2443, 1387), 960, 96) == (3, 6)
    # Reaching above the overlap does need the upper row.
    assert tiles_touching(FRAME, (282, 700, 2443, 1387), 960, 96) == (6, 6)


def test_region_spans_skip_a_tile_that_only_adds_a_covered_strip():
    # Rows on 1440: (0, 960) and (864, 1440); only the second owns y 960+.
    assert _region_spans(1440, 960, 96, 892, 1387) == [(864, 1440)]
    assert _region_spans(1440, 960, 96, 100, 500) == [(0, 960)]
    assert _region_spans(1440, 960, 96, 800, 1100) == [(0, 960), (864, 1440)]
    # Wholly inside the overlap band: the later tile sees all of it.
    assert _region_spans(1440, 960, 96, 870, 950) == [(864, 1440)]
    # Columns on 2560: (0, 960), (864, 1824), (1728, 2560).
    assert _region_spans(2560, 960, 96, 900, 1800) == [(864, 1824)]
    assert _region_spans(2560, 960, 96, 282, 2443) == [(0, 960), (864, 1824), (1728, 2560)]


def backend_reporting_one_line_per_tile():
    """Every tile 'detects' one line clear of its edges; calls are counted."""

    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend._tile_size = 960
    backend._tile_overlap = 96
    backend._detection_cache = OrderedDict()
    backend._detection_cache_limit = 0
    calls = []

    def detector(tile):
        calls.append(tile.shape)
        box = np.asarray([[200, 300], [300, 300], [300, 340], [200, 340]], dtype=np.float32)
        return [box], None

    backend._detector = detector
    return backend, calls


def test_a_region_skips_tiles_and_keeps_only_lines_centred_in_it():
    backend, calls = backend_reporting_one_line_per_tile()
    image = np.zeros((1440, 2560, 3), dtype=np.uint8)

    boxes = backend._detect_boxes(image, region=(400, 1000, 2100, 1400))

    assert len(calls) == 3, "only the lower tile row touches the region"
    lefts = sorted(int(box[:, 0].min()) for box in boxes)
    # Lower-row tiles start at x 0, 864 and 1728; the first box (x 200-300) is
    # outside the region, the other two are inside it.
    assert lefts == [1064, 1928]


def test_without_a_region_every_tile_runs():
    backend, calls = backend_reporting_one_line_per_tile()
    backend._detect_boxes(np.zeros((1440, 2560, 3), dtype=np.uint8))

    assert len(calls) == 6


def test_live_region_show_reports_the_saved_box(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert main(["live-region", "--show"]) == 0
    assert "No live region is saved" in capsys.readouterr().out

    Config().set("live.region", region_setting((400, 1000, 2100, 1400), FRAME))
    assert main(["live-region", "--show"]) == 0
    output = capsys.readouterr().out
    assert "x 400-2100, y 1000-1400 on a 2560x1440 frame" in output
    assert "3 of 6 tiles" in output


def test_live_region_switches_are_exclusive():
    with pytest.raises(SystemExit):
        main(["live-region", "--show", "--clear"])


def test_region_delay_defaults_to_time_to_switch_to_the_game():
    assert region_delay([]) == REGION_DELAY_SECONDS == 5
    assert region_delay(["--delay", "2.5"]) == 2.5
    assert region_delay(["--delay=0"]) == 0
    # The service clamps what reaches it; the CLI rejects it first.
    assert region_delay(["--delay", "-3"]) == 0
    assert region_delay(["--delay", "999"]) == 60
    assert region_delay(["--delay", "soon"]) == REGION_DELAY_SECONDS


def test_the_cli_rejects_a_delay_out_of_range(capsys):
    for value in ("-1", "61"):
        with pytest.raises(SystemExit):
            main(["live-region", "--delay", value])
    assert "--delay must be between 0 and 60 seconds" in capsys.readouterr().err


def test_a_real_frame_reads_the_same_lines_in_the_region_as_the_full_frame():
    """Skipping tiles must not change any line inside the region."""

    frame = frame_path("vn_region.png")
    from PIL import Image

    from jitenrt.ocr import OcrEngine, _centred_in

    # Tiles belong to PaddleOCR detection, so not MeikiOCR, the default.
    config = Config()
    config.set("ocr.backend", "auto", save=False)
    try:
        engine = OcrEngine(config)
        backend = engine.load()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"OCR unavailable: {exc}")
    image = Image.open(frame).convert("RGB")
    # The box drawn in the live test, whose top lies in the row overlap.
    region = (282, 892, 2443, 1387)

    backend._detection_cache.clear()
    backend._recognition_cache.clear()
    full = engine.recognize_progressively(image)
    backend._detection_cache.clear()
    backend._recognition_cache.clear()
    limited = engine.recognize_progressively(image, region=region)

    inside = tuple(
        item for item in full
        if _centred_in(np.asarray([[p.x, p.y] for p in item.polygon]), region)
    )
    assert limited == inside
    assert len(limited) >= 2
