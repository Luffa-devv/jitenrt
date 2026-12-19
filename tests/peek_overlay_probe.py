"""Drive real ScanOverlays in "peek" and "full" mode under Xvfb, with a throwaway
dictionary; prints JSON for test_peek_overlay_live.py."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from PIL import Image  # noqa: E402

from jitenrt.dictionaries import DictionaryDatabase  # noqa: E402
from jitenrt.models import Point, TextRegion  # noqa: E402
from jitenrt.overlay import ScanOverlay  # noqa: E402

WIDTH, HEIGHT = 1280, 720


def region(text: str, left: int, top: int, right: int, bottom: int) -> TextRegion:
    return TextRegion(
        polygon=(Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom)),
        text=text,
        confidence=0.99,
    )


def state(overlay: ScanOverlay) -> dict:
    cursor = overlay.canvas.get_cursor()
    return {
        "mode": overlay.mode,
        "hint_visible": overlay.hint.get_visible(),
        "hint": overlay.hint.get_text(),
        "spinner_visible": overlay.spinner.get_visible(),
        "spinner_corner": overlay.spinner.get_halign() == Gtk.Align.END
        and overlay.spinner.get_valign() == Gtk.Align.START,
        "cursor": cursor.get_name() if cursor is not None else None,
    }


def main() -> int:
    results: dict[str, object] = {}
    database = DictionaryDatabase(Path(tempfile.mkdtemp()) / "dictionaries.sqlite3")
    image = Image.new("RGB", (WIDTH, HEIGHT), (20, 20, 28))
    app = Gtk.Application(application_id="io.github.JitenRT.PeekOverlayProbe")
    steps = []

    chinese = DictionaryDatabase(Path(tempfile.mkdtemp()) / "dictionaries-zh.sqlite3", language="zh")

    def make(name: str, mode: str, dictionaries: DictionaryDatabase = database) -> ScanOverlay:
        selections = []
        overlay = ScanOverlay(
            app,
            image,
            dictionaries,
            on_selection=lambda _overlay, selection: selections.append(selection.box),
            selection_mode=mode,
        )
        results[f"{name}_selections"] = selections
        results[f"{name}_before_show"] = state(overlay)
        overlay.show()
        return overlay

    overlays: dict[str, ScanOverlay] = {}

    def recognising():
        overlays["found"] = make("found", "peek")
        overlays["empty"] = make("empty", "peek")
        overlays["empty_chinese"] = make("empty_chinese", "peek", chinese)
        overlays["failed"] = make("failed", "peek")
        overlays["full"] = make("full", "full")

    def after_accept():
        for name, overlay in overlays.items():
            results[f"{name}_recognising"] = state(overlay)

    pointer_reports: list[tuple[float, float]] = []

    def progressive():
        # A peek whose lines arrive one at a time, the hovered one first.
        overlay = ScanOverlay(
            app,
            image,
            database,
            on_selection=lambda _overlay, _selection: None,
            selection_mode="peek",
            on_pointer=lambda x, y: pointer_reports.append((round(x), round(y))),
        )
        overlay.show()
        overlays["progressive"] = overlay

    def partial():
        overlay = overlays["progressive"]
        lower = region("答えは本当にある", 100, 400, 520, 460)
        # The pointer rests on the lower line before any text is known.
        overlay._pointer_entered(None, 300, 430)
        overlay.update_regions((lower,), final=False)
        results["partial"] = state(overlay)
        results["partial_highlight"] = overlay.highlight[0].text if overlay.highlight else None
        results["partial_key"] = list(overlay._hover_key) if overlay._hover_key else None
        upper = region("僕たちにとっては", 100, 100, 520, 160)
        overlay.update_regions((upper, lower), final=True)
        results["final"] = state(overlay)
        results["final_highlight"] = overlay.highlight[0].text if overlay.highlight else None
        results["final_key"] = list(overlay._hover_key) if overlay._hover_key else None
        results["pointer_reports"] = pointer_reports[:3]
        overlay.close()

    def finish():
        overlays["found"].update_regions((region("夜空とは", 100, 100, 400, 160),))
        overlays["empty"].update_regions(())
        overlays["empty_chinese"].update_regions(())
        overlays["failed"].show_error("OCR failed: model missing")
        overlays["full"].update_regions((region("夜空とは", 100, 100, 400, 160),))
        for name, overlay in overlays.items():
            results[f"{name}_done"] = state(overlay)
        for overlay in overlays.values():
            overlay.close()

    # Locking. Steps are 300 ms apart, past the 220 ms hide delay.
    upper_line = region("夜空とは", 100, 100, 400, 160)
    lower_line = region("答えは本当にある", 100, 400, 520, 460)

    def lock_state(overlay: ScanOverlay) -> dict:
        return {
            "locked": overlay._locked,
            "popup": overlay.popup.get_visible(),
            "word": overlay.highlight[0].text if overlay.highlight else None,
            "mode": overlay.mode,
            "tooltip": overlay.lock_icon.get_tooltip_text(),
        }

    def lock_open():
        overlay = ScanOverlay(
            app, image, database, on_selection=lambda _overlay, _selection: None, selection_mode="peek"
        )
        overlay.show()
        overlays["lock"] = overlay

    def lock_click_word():
        overlay = overlays["lock"]
        overlay.update_regions((upper_line, lower_line))
        overlay._motion(None, 150, 130)
        results["lock_unlocked_hover"] = lock_state(overlay)
        overlay._click(None, 1, 150, 130)
        results["lock_after_click"] = lock_state(overlay)
        # Across the other line and out over empty space, as the pointer
        # goes on its way to a card placed far off.
        overlay._motion(None, 300, 430)
        overlay._motion(None, 900, 650)
        overlay._leave(None)

    def lock_held():
        overlay = overlays["lock"]
        results["lock_after_moving_away"] = lock_state(overlay)
        overlay._click(None, 1, 300, 430)
        results["lock_moved_to_other_word"] = lock_state(overlay)
        overlay._click(None, 1, 300, 430)
        results["lock_same_word_again"] = lock_state(overlay)
        overlay._click(None, 1, 300, 430)
        overlay._lock_clicked(None, 1, 5, 5)
        results["lock_icon_click"] = lock_state(overlay)
        overlay._lock_clicked(None, 1, 5, 5)
        overlay._click(None, 1, 900, 650)
        results["lock_empty_click"] = lock_state(overlay)

    def lock_released():
        overlay = overlays["lock"]
        results["lock_after_empty_click_delay"] = lock_state(overlay)
        overlay._motion(None, 150, 130)
        overlay._click(None, 1, 150, 130)
        _minimum, natural, _b, _c = overlay.popup.measure(Gtk.Orientation.VERTICAL, overlay.popup_width)
        results["lock_card_height"] = natural
        overlay.close()
        results["lock_after_close"] = overlay._locked

    steps.extend([
        recognising, after_accept, finish, progressive, partial,
        lock_open, lock_click_word, lock_held, lock_released,
    ])

    def run_next() -> bool:
        if steps:
            steps.pop(0)()
            return True
        print(json.dumps(results))
        app.quit()
        return False

    def activate(application):
        application.hold()
        GLib.timeout_add(300, run_next)

    app.connect("activate", activate)
    app.run([sys.argv[0]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
