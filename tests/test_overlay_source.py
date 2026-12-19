from __future__ import annotations

from pathlib import Path

from PIL import Image

from jitenrt.overlay import (
    ScanOverlay,
    binarized_hover_tile,
    normalize_hover_backdrop,
    popup_placement,
)


ROOT = Path(__file__).resolve().parents[1]


def test_application_has_no_management_window_or_dialogs():
    application = (ROOT / "src" / "jitenrt" / "application.py").read_text(
        encoding="utf-8"
    )

    assert "class MainWindow" not in application
    assert "Gtk.HeaderBar" not in application
    assert "Gtk.StackSidebar" not in application
    assert "Gtk.FileDialog" not in application
    assert "Gtk.AlertDialog" not in application
    # Problems go to the notification server directly: no window, no focus.
    assert "Gio.Notification" not in application
    assert "org.freedesktop.Notifications" in application
    assert "ScanOverlay" in application


def test_overlay_supports_saved_full_and_region_modes():
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")

    assert 'selection_mode: str = "ask"' in overlay
    assert 'self.selection_mode in ("full", "peek")' in overlay
    assert 'self.selection_mode == "region"' in overlay
    assert 'return self.selection_mode == "peek"' in overlay
    assert "self._accept_full_image" in overlay


def test_x11_overlay_fullscreens_on_the_captured_monitor():
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")

    assert "self.window.fullscreen_on_monitor(monitor)" in overlay
    assert "monitor.get_connector()" in overlay


def test_hover_overlay_keeps_captured_picture_visible():
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")

    assert "self.picture.set_visible(True)" in overlay
    assert "self.picture.set_visible(False)" not in overlay


def test_hover_backdrop_defaults_to_binarized_and_rejects_unknown_values():
    assert normalize_hover_backdrop("binarized") == "binarized"
    assert normalize_hover_backdrop("translucent") == "translucent"
    assert normalize_hover_backdrop("off") == "off"
    assert normalize_hover_backdrop("invalid") == "binarized"


def test_binarized_hover_tile_handles_light_and_dark_text():
    dark = Image.new("RGB", (9, 9), "black")
    dark.putpixel((4, 4), (255, 255, 255))
    _bounds, dark_tile = binarized_hover_tile(dark, (2, 2, 7, 7), padding=0)
    assert dark_tile.getpixel((2, 2)) == (255, 255, 255)
    assert dark_tile.getpixel((0, 0)) == (0, 0, 0)

    light = Image.new("RGB", (9, 9), "white")
    light.putpixel((4, 4), (0, 0, 0))
    _bounds, light_tile = binarized_hover_tile(light, (2, 2, 7, 7), padding=0)
    assert light_tile.getpixel((2, 2)) == (255, 255, 255)
    assert light_tile.getpixel((0, 0)) == (0, 0, 0)

    dark_tile.close()
    light_tile.close()
    dark.close()
    light.close()


def test_dictionary_popup_can_be_entered_and_scrolled():
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")

    assert 'popup_motion.connect("enter", self._popup_enter)' in overlay
    assert 'popup_motion.connect("leave", self._popup_leave)' in overlay
    assert "Gtk.EventControllerScroll.new" in overlay
    assert "Gtk.PropagationPhase.CAPTURE" in overlay
    assert "self.popup_scroll.set_overlay_scrolling(False)" in overlay
    # The delay used to be the literal 220 asserted here. It is configurable
    # now, so pin the wiring rather than the number.
    assert "self.popup_hide_delay_ms, self._finish_popup_hide" in overlay


def test_overlay_windows_are_destroyed_and_release_native_resources():
    overlay = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")

    assert "self.window.set_hide_on_close(False)" in overlay
    assert "self.window.destroy()" in overlay
    assert "self.picture.set_paintable(None)" in overlay
    assert "self.image.close()" in overlay


def test_overlay_disposal_drops_every_per_scan_payload():
    class FakeGLib:
        removed = []

        @classmethod
        def source_remove(cls, source_id):
            cls.removed.append(source_id)

    class FakeSpinner:
        stopped = False

        def stop(self):
            self.stopped = True

    class FakePicture:
        paintable = object()

        def set_paintable(self, value):
            self.paintable = value

    class FakeLine:
        def __init__(self, body):
            self.body = body

        def get_next_sibling(self):
            index = self.body.children.index(self)
            following = self.body.children[index + 1 :]
            return following[0] if following else None

    class FakeBody:
        """The popup body is a box of per-line labels now, not one label."""

        def __init__(self):
            self.children = [FakeLine(self), FakeLine(self)]

        def get_first_child(self):
            return self.children[0] if self.children else None

        def remove(self, child):
            self.children.remove(child)

    class FakePopup:
        visible = True

        def set_visible(self, value):
            self.visible = value

    class FakeImage:
        closed = False

        def close(self):
            self.closed = True

    closed = []
    overlay = ScanOverlay.__new__(ScanOverlay)
    overlay.mode = "hover"
    overlay.GLib = FakeGLib
    overlay._hint_timeout_id = 17
    overlay._popup_hide_timeout_id = 23
    overlay._popup_settle_id = 29
    overlay._popup_hovered = True
    overlay._locked = True
    overlay.spinner = FakeSpinner()
    overlay.picture = FakePicture()
    overlay.popup_body = FakeBody()
    overlay.popup = FakePopup()
    overlay.regions = (object(),)
    overlay.highlight = object()
    overlay._hover_backdrop_bounds = (1, 2, 3, 4)
    overlay._hover_backdrop_data = bytearray(b"backdrop")
    overlay._hover_backdrop_surface = object()
    overlay.selection = object()
    overlay._hover_key = (1, 2)
    overlay._drag_start = (1, 2)
    overlay._drag_end = (3, 4)
    overlay.image = FakeImage()
    overlay.on_selection = object()
    overlay._close_notified = False
    overlay.on_close = lambda item: closed.append(item)

    overlay._dispose()

    assert FakeGLib.removed == [17, 23, 29]
    assert overlay.picture.paintable is None
    assert overlay.popup_body.children == []
    assert overlay.image.closed is True
    assert overlay.regions == ()
    assert overlay._hover_backdrop_surface is None
    assert overlay._hover_backdrop_data is None
    assert overlay.on_selection is None
    assert overlay.on_close is None
    assert closed == [overlay]
    # Letting go of the trigger closes the peek, and takes any lock with it.
    assert overlay._locked is False


def test_entering_popup_cancels_pending_hide():
    class FakeGLib:
        removed = []

        @classmethod
        def source_remove(cls, source_id):
            cls.removed.append(source_id)

    overlay = ScanOverlay.__new__(ScanOverlay)
    overlay.GLib = FakeGLib
    overlay._popup_hovered = False
    overlay._popup_hide_timeout_id = 31

    overlay._popup_enter(None, 20, 30)

    assert overlay._popup_hovered is True
    assert overlay._popup_hide_timeout_id is None
    assert FakeGLib.removed == [31]


def test_popup_scroll_changes_only_its_vertical_adjustment():
    class FakePopup:
        def get_visible(self):
            return True

    class FakeAdjustment:
        value = 0.0

        def get_lower(self):
            return 0.0

        def get_upper(self):
            return 1000.0

        def get_page_size(self):
            return 300.0

        def get_step_increment(self):
            return 10.0

        def get_value(self):
            return self.value

        def set_value(self, value):
            self.value = value

    adjustment = FakeAdjustment()

    class FakeScrolledWindow:
        def get_vadjustment(self):
            return adjustment

    overlay = ScanOverlay.__new__(ScanOverlay)
    overlay.popup = FakePopup()
    overlay.popup_scroll = FakeScrolledWindow()

    assert overlay._popup_scroll(None, 0, 1) is True
    assert adjustment.value == 44.0
    assert overlay._popup_scroll(None, 0, -1) is True
    assert adjustment.value == 0.0


def test_popup_is_clamped_when_its_height_is_underreported():
    """GTK under-reports height until the card is laid out; clamp anyway."""

    placement = popup_placement(
        pointer_x=400,
        pointer_y=560,
        viewport_width=1920,
        viewport_height=600,
        popup_width=480,
        natural_height=520,
    )
    assert placement.y >= 0
    assert placement.y + min(520, placement.max_height) <= 600


def test_popup_never_leaves_the_viewport_for_any_pointer_position():
    for pointer_y in range(0, 1080, 60):
        for natural in (80, 400, 900):
            placement = popup_placement(
                pointer_x=960,
                pointer_y=pointer_y,
                viewport_width=1920,
                viewport_height=1080,
                popup_width=480,
                natural_height=natural,
            )
            height = min(natural, placement.max_height)
            assert 0 <= placement.x
            assert placement.x + 480 <= 1920
            assert 0 <= placement.y
            assert placement.y + height <= 1080


def _hover_overlay(glib, delay=220):
    """A ScanOverlay wired just enough to exercise the hide timer."""

    class FakePopup:
        visible = True

        def get_visible(self):
            return self.visible

        def set_visible(self, value):
            self.visible = value

    overlay = ScanOverlay.__new__(ScanOverlay)
    overlay.mode = "hover"
    overlay.GLib = glib
    overlay.popup = FakePopup()
    overlay._popup_hovered = False
    overlay._locked = False
    overlay._popup_hide_timeout_id = None
    overlay.popup_hide_delay_ms = delay
    return overlay


class _RecordingGLib:
    def __init__(self):
        self.added = []
        self.removed = []
        self._next = 100

    def timeout_add(self, interval, callback):
        self.added.append(interval)
        self._next += 1
        return self._next

    def source_remove(self, source_id):
        self.removed.append(source_id)


def test_hide_delay_comes_from_configuration():
    glib = _RecordingGLib()
    overlay = _hover_overlay(glib, delay=900)
    overlay._schedule_popup_hide()
    assert glib.added == [900]


def test_a_pending_hide_is_not_restarted_while_it_waits():
    """The hide delay counts from leaving the text, not from the last motion."""

    glib = _RecordingGLib()
    overlay = _hover_overlay(glib)
    overlay._schedule_popup_hide()
    overlay._schedule_popup_hide()
    overlay._schedule_popup_hide()
    assert glib.added == [220], "a pending hide was replaced"
    assert glib.removed == [], "a pending hide was cancelled"


def test_a_locked_popup_never_schedules_its_hide():
    glib = _RecordingGLib()
    overlay = _hover_overlay(glib)
    overlay._locked = True
    overlay._schedule_popup_hide()
    assert glib.added == []
    # And a hide already pending when the lock came on does not go through.
    assert overlay._finish_popup_hide() is False
    assert overlay.popup.visible is True


def test_the_popup_is_shown_before_it_is_placed():
    """GTK measures a hidden widget as zero high, so show the popup before placing it."""

    source = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")
    motion = source[source.index("def _motion("):source.index("def _position_popup(")]
    assert motion.index("self.popup.set_visible(True)") < motion.index(
        "self._position_popup(x, y)"
    ), "the popup must be visible before it is measured and placed"


def test_motion_over_empty_space_does_not_cancel_the_pending_hide():
    source = (ROOT / "src" / "jitenrt" / "overlay.py").read_text(encoding="utf-8")
    motion = source[source.index("def _motion("):source.index("def _position_popup(")]
    cancel = motion.index("self._cancel_popup_hide()")
    schedule = motion.index("self._schedule_popup_hide()")
    assert schedule < cancel, "cancelling before the hit test restarts the timer"
