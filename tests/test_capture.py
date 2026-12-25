from __future__ import annotations

import threading
import time

import pytest
from PIL import Image

from jitenrt import capture as capture_module
from jitenrt.capture import (
    CaptureManager,
    CaptureUnavailable,
    PipeWireStream,
    X11Monitor,
    X11Stream,
    appsink_pipeline,
    capture_backend_name,
    display_session,
    parse_xrandr_monitors,
    pipewire_buffer_options,
    rgb_image,
)
from jitenrt.config import Config
from jitenrt.portal import (
    CURSOR_EMBEDDED,
    CURSOR_HIDDEN,
    CURSOR_METADATA,
    choose_cursor_mode,
)


class FakeSink:
    """appsink with max-buffers=1 drop=true: holds only the newest sample."""

    def __init__(self):
        self.waiting = None

    def emit(self, signal, timeout):
        assert signal == "try-pull-sample"
        assert timeout == 0
        sample, self.waiting = self.waiting, None
        return sample


def fake_stream():
    stream = PipeWireStream.__new__(PipeWireStream)
    stream._condition = threading.Condition()
    stream._pull_lock = threading.Lock()
    stream._frame = None
    stream._sequence = 0
    stream.sink = FakeSink()
    stream.decoded = []

    def decode(sample):
        stream.decoded.append(sample)
        return Image.new("RGB", (2, 2), sample)

    stream._decode = decode
    return stream


def arrive(stream, colour):
    """What a new PipeWire frame does: replace appsink's sample, then count."""

    stream.sink.waiting = colour
    with stream._condition:
        stream._sequence += 1
        stream._condition.notify_all()


def test_frame_can_wait_for_a_newer_pipewire_sample():
    stream = fake_stream()
    arrive(stream, "black")
    assert stream.frame(timeout=1.0).getpixel((0, 0)) == (0, 0, 0)

    def publish_new_frame():
        time.sleep(0.02)
        arrive(stream, "white")

    worker = threading.Thread(target=publish_new_frame)
    worker.start()
    result = stream.frame(timeout=1.0, after_sequence=1)
    worker.join()

    assert result.getpixel((0, 0)) == (255, 255, 255)


def test_frames_are_decoded_only_when_asked_for():
    """The idle cost this replaced: every frame decoded whether wanted or not."""

    stream = fake_stream()
    for colour in ("red", "green", "blue"):
        arrive(stream, colour)

    assert stream.decoded == []
    assert stream.frame(timeout=1.0).getpixel((0, 0)) == (0, 0, 255)
    assert stream.decoded == ["blue"]


def test_no_new_sample_reuses_the_cached_newest_frame():
    """A damage-driven stream sends nothing while the screen is still."""

    stream = fake_stream()
    arrive(stream, "white")
    first = stream.frame(timeout=1.0)
    second = stream.frame(timeout=1.0)

    assert first.getpixel((0, 0)) == second.getpixel((0, 0)) == (255, 255, 255)
    assert stream.decoded == ["white"]
    assert second is not first


def test_no_frame_newer_than_the_overlay_times_out_instead_of_reusing_it():
    """The cached frame may show the overlay itself; never hand it back."""

    stream = fake_stream()
    arrive(stream, "white")
    stream.frame(timeout=1.0)

    with pytest.raises(CaptureUnavailable):
        stream.frame(timeout=0.05, after_sequence=stream.sequence)


def test_rgb_image_decodes_every_screen_cast_layout_with_row_padding():
    layouts = {
        "BGRx": [3, 2, 1, 0], "BGRA": [3, 2, 1, 255], "RGBx": [1, 2, 3, 0], "RGBA": [1, 2, 3, 255],
        "xRGB": [0, 1, 2, 3], "ARGB": [255, 1, 2, 3], "xBGR": [0, 3, 2, 1], "ABGR": [255, 3, 2, 1],
        "RGB": [1, 2, 3], "BGR": [3, 2, 1],
    }
    for video_format, pixel in layouts.items():
        row = bytes(pixel) * 3 + bytes(5)
        image = rgb_image(memoryview(row * 2), 3, 2, len(row), video_format)

        assert image.mode == "RGB", video_format
        assert image.getpixel((2, 1)) == (1, 2, 3), video_format


def test_rgb_image_rejects_unknown_layouts():
    with pytest.raises(CaptureUnavailable, match="NV12"):
        rgb_image(b"\0" * 16, 2, 2, 4, "NV12")


def _gstreamer_or_skip():
    try:
        import gi

        gi.require_version("Gst", "1.0")
        gi.require_version("GstApp", "1.0")
        gi.require_version("GstVideo", "1.0")
        from gi.repository import Gst
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"GStreamer is unavailable: {exc}")
    Gst.init(None)
    if Gst.ElementFactory.find("videotestsrc") is None:
        pytest.skip("videotestsrc is not installed")


@pytest.mark.parametrize("video_format", ["BGRx", "RGBA", "xRGB", "RGB", "I420"])
def test_real_pipeline_decodes_on_demand(video_format):
    """The production sink fed by videotestsrc; videoconvert must handle I420."""

    _gstreamer_or_skip()
    stream = PipeWireStream.__new__(PipeWireStream)
    stream._build(
        "videotestsrc is-live=true pattern=solid-color foreground-color=0xff3366cc ! "
        f"video/x-raw,format={video_format},width=64,height=48,framerate=30/1"
    )
    stream.start()
    try:
        deadline = time.monotonic() + 5
        while stream.sequence < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert stream.sequence >= 3
        assert stream._frame is None, "nothing should be decoded before it is asked for"

        image = stream.frame(timeout=5.0)
        newer = stream.frame(timeout=5.0, after_sequence=stream.sequence)
    finally:
        stream.close()

    assert image.size == (64, 48)
    tolerance = 0 if video_format != "I420" else 6
    for channel, expected in zip(newer.getpixel((10, 10)), (0x33, 0x66, 0xCC)):
        assert abs(channel - expected) <= tolerance, (video_format, newer.getpixel((10, 10)))


def test_appsink_pipeline_keeps_only_the_newest_sample():
    description = appsink_pipeline("fakesrc")

    assert description.startswith("fakesrc ! ")
    assert "max-buffers=1 drop=true" in description
    assert "format=RGB !" not in description


@pytest.mark.parametrize("desktop", ["KDE", "sway", ""])
def test_desktops_with_few_buffers_get_them_back_at_once(desktop):
    """KWin shares 2 to 4 buffers; the plugin's own minimum is 8."""

    assert pipewire_buffer_options(desktop) == "min-buffers=1 always-copy=true "


@pytest.mark.parametrize("desktop", ["GNOME", "ubuntu:GNOME", "GNOME-Classic:GNOME"])
def test_gnome_keeps_the_plugins_own_buffer_settings(desktop):
    assert pipewire_buffer_options(desktop) == ""


def test_the_plugin_accepts_the_buffer_settings():
    _gstreamer_or_skip()
    from gi.repository import Gst

    if Gst.ElementFactory.find("pipewiresrc") is None:
        pytest.skip("the PipeWire plugin is not installed")
    element = Gst.parse_launch(f"pipewiresrc name=source {pipewire_buffer_options('KDE')}! fakesink")
    source = element.get_by_name("source")
    assert source.get_property("min-buffers") == 1
    assert source.get_property("always-copy")


def test_cursor_mode_prefers_what_was_asked_for():
    all_modes = CURSOR_HIDDEN | CURSOR_EMBEDDED | CURSOR_METADATA

    assert choose_cursor_mode("hidden", all_modes) == CURSOR_HIDDEN
    assert choose_cursor_mode("embedded", all_modes) == CURSOR_EMBEDDED
    # GNOME 50.6 reported 7; a portal without hidden falls back to embedded.
    assert choose_cursor_mode("hidden", CURSOR_EMBEDDED | CURSOR_METADATA) == CURSOR_EMBEDDED
    assert choose_cursor_mode("hidden", CURSOR_HIDDEN) == CURSOR_HIDDEN
    assert choose_cursor_mode("embedded", CURSOR_HIDDEN) == CURSOR_HIDDEN


def test_cursor_mode_falls_back_to_embedded_when_the_portal_will_not_say():
    assert choose_cursor_mode("hidden", None) == CURSOR_EMBEDDED


def test_capture_manager_passes_the_configured_cursor_to_the_portal(tmp_path, monkeypatch):
    calls = []

    class FakePortal:
        def start(self, token, cursor="hidden"):
            calls.append((token, cursor))
            return capture_module.ScreenCastInfo("/session", 1, 3, "")

    class FakeStream:
        sequence = 1

        def __init__(self, info):
            self.info = info

        def start(self):
            return None

        def frame(self, timeout, after_sequence=None):
            return Image.new("RGB", (2, 2))

    monkeypatch.setattr(capture_module, "ScreenCastPortal", FakePortal)
    monkeypatch.setattr(capture_module, "PipeWireStream", FakeStream)
    monkeypatch.setattr(capture_module, "capture_backend_name", lambda _config: "portal")
    config = Config(tmp_path / "config.json")

    CaptureManager(config).connect()
    config.set("capture.cursor", "embedded")
    CaptureManager(config).connect()

    assert calls == [("", "hidden"), ("", "embedded")]


def test_normal_capture_reuses_latest_pipewire_frame_without_waiting_for_another():
    calls = []

    class FakeStream:
        sequence = 8

        def frame(self, timeout, after_sequence=None):
            calls.append((timeout, after_sequence))
            return Image.new("RGB", (2, 2), "white")

    manager = CaptureManager.__new__(CaptureManager)
    manager.stream = FakeStream()
    manager.status_callback = lambda _status: None

    image = manager.capture()

    assert image.getpixel((0, 0)) == (255, 255, 255)
    assert calls == [(2.0, None)]


def test_overlay_replacement_waits_only_for_its_saved_pipewire_sequence():
    calls = []

    class FakeStream:
        sequence = 12

        def frame(self, timeout, after_sequence=None):
            calls.append((timeout, after_sequence))
            return Image.new("RGB", (2, 2), "black")

    manager = CaptureManager.__new__(CaptureManager)
    manager.stream = FakeStream()
    manager.status_callback = lambda _status: None

    manager.capture(after_sequence=11)

    assert calls == [(2.0, 11)]


def test_screenshot_portal_fallback_has_been_removed():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    capture_source = (root / "src" / "jitenrt" / "capture.py").read_text()
    portal_source = (root / "src" / "jitenrt" / "portal.py").read_text()

    assert "ScreenshotPortal" not in capture_source
    assert "org.freedesktop.portal.Screenshot" not in portal_source


def test_display_session_prefers_reported_wayland_over_xwayland_display():
    environment = {
        "XDG_SESSION_TYPE": "wayland",
        "WAYLAND_DISPLAY": "wayland-0",
        "DISPLAY": ":0",
    }

    assert display_session(environment) == "wayland"
    assert capture_backend_name(Config(), environment) == "portal"


def test_x11_session_selects_x11_backend(monkeypatch):
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")

    assert capture_backend_name(Config()) == "x11"


def test_xrandr_monitor_parser_keeps_geometry_and_primary_marker():
    monitors = parse_xrandr_monitors(
        """Monitors: 2
 0: +*eDP-1 1920/344x1080/194+0+0  eDP-1
 1: +HDMI-1 2560/600x1440/340+1920+0  HDMI-1
"""
    )

    assert monitors == (
        X11Monitor("eDP-1", 0, 0, 1920, 1080, True),
        X11Monitor("HDMI-1", 1920, 0, 2560, 1440, False),
    )


def test_x11_stream_captures_only_selected_monitor(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":44")
    stream = X11Stream()
    monitor = X11Monitor("HDMI-1", 1920, 0, 2560, 1440)
    monkeypatch.setattr(stream, "_select_monitor", lambda: monitor)
    calls = []

    def grab(*, bbox, xdisplay):
        calls.append((bbox, xdisplay))
        return Image.new("RGB", (4, 3), "white")

    monkeypatch.setattr("PIL.ImageGrab.grab", grab)
    image = stream.frame()

    assert image.size == (4, 3)
    assert calls == [(monitor.box, ":44")]
    assert stream.sequence == 1
