"""Drive a real ScanOverlay and print where the popup lands, one JSON object per
hover, for test_overlay_placement_live.py. Run it as

    xvfb-run -a --server-args="-screen 0 1920x1080x24" \\
      env -u WAYLAND_DISPLAY GDK_BACKEND=x11 GSK_RENDERER=cairo \\
      python tests/gtk_overlay_probe.py

so GTK can't reach a Wayland session and open on the real monitor.
"""

from __future__ import annotations

import json
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from PIL import Image  # noqa: E402

from jitenrt.dictionaries import DictionaryDatabase  # noqa: E402
from jitenrt.models import Point, TextRegion  # noqa: E402
from jitenrt.overlay import ScanOverlay  # noqa: E402


WIDTH, HEIGHT = 1920, 1080
POPUP_WIDTH = 480


def region(text: str, left: int, top: int, right: int, bottom: int) -> TextRegion:
    return TextRegion(
        polygon=(
            Point(left, top),
            Point(right, top),
            Point(right, bottom),
            Point(left, bottom),
        ),
        text=text,
        confidence=0.99,
    )


# A two-line dialogue box near the top, and a dense backlog page.
SCENARIOS = {
    "two-line dialogue": (
        (
            region("僕たちにとって、", 60, 30, 700, 95),
            region("夜空とは、写真や絵画に登場する遠い背景だ。", 60, 110, 1500, 175),
        ),
        (1180, 140),
    ),
    "dialogue near the bottom": (
        (
            region("友人の訴えに、", 60, 900, 700, 965),
            region("先生は心底面倒そうに", 60, 980, 900, 1045),
        ),
        (400, 1010),
    ),
    "dense backlog": (
        tuple(
            region(f"あるときは手紙を窓から捨てられた。{index}", 60, 40 + index * 78, 1500, 95 + index * 78)
            for index in range(12)
        ),
        # Inside line 4 (352..407), not the gap between lines.
        (700, 380),
    ),
}


def main() -> int:
    results: list[dict] = []

    def run(app: Gtk.Application) -> None:
        database = DictionaryDatabase()
        image = Image.new("RGB", (WIDTH, HEIGHT), (20, 20, 28))
        overlay = ScanOverlay(app, image, database, on_selection=lambda *a: None)
        overlay.show()
        overlay.mode = "hover"

        pending = list(SCENARIOS.items())
        state = {"frame": 0, "current": None}

        def tick(*_args):
            state["frame"] += 1
            frame = state["frame"]
            if frame % 4 == 1:
                if not pending:
                    app.quit()
                    return GLib.SOURCE_REMOVE
                name, (regions, pointer) = pending.pop(0)
                state["current"] = (name, regions, pointer)
                overlay.regions = regions
                overlay._hover_key = None
                # Each scenario is a first hover, with the popup still hidden.
                overlay.popup.set_visible(False)
                transform = overlay._transform()
                overlay._motion(None, *transform.to_widget(*pointer))
            elif frame % 4 == 0 and state["current"]:
                name, regions, pointer = state["current"]
                transform = overlay._transform()
                x = overlay.popup.get_margin_start()
                y = overlay.popup.get_margin_top()
                height = overlay.popup.get_height()
                box = (x, y, x + POPUP_WIDTH, y + height)
                covered = []
                for item in regions:
                    left, top, right, bottom = item.bounds
                    start = transform.to_widget(left, top)
                    end = transform.to_widget(right, bottom)
                    if (
                        min(box[2], end[0]) - max(box[0], start[0]) > 0
                        and min(box[3], end[1]) - max(box[1], start[1]) > 0
                    ):
                        covered.append(item.text[:12])
                pointer_widget = transform.to_widget(*pointer)
                # The inviolable rule: whatever else is covered, never the
                # span being looked up.
                covers_hovered = False
                if overlay.highlight is not None:
                    hovered, start, length = overlay.highlight
                    left, top, right, bottom = hovered.span_bounds(start, length)
                    span_start = transform.to_widget(left, top)
                    span_end = transform.to_widget(right, bottom)
                    covers_hovered = (
                        min(box[2], span_end[0]) - max(box[0], span_start[0]) > 0
                        and min(box[3], span_end[1]) - max(box[1], span_start[1]) > 0
                    )
                results.append(
                    {
                        "scenario": name,
                        "popup": box,
                        "height": height,
                        "viewport": [WIDTH, HEIGHT],
                        "covered": covered,
                        "covers_hovered": covers_hovered,
                        "covers_pointer": (
                            box[0] <= pointer_widget[0] <= box[2]
                            and box[1] <= pointer_widget[1] <= box[3]
                        ),
                    }
                )
            overlay.window.add_tick_callback(tick)
            return GLib.SOURCE_REMOVE

        overlay.window.add_tick_callback(tick)

    application = Gtk.Application(application_id="dev.jitenrt.overlayprobe")
    application.connect("activate", run)
    application.run([])
    json.dump(results, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
