#!/usr/bin/env python3
"""Render the real dictionary popup, uncapped in height, to a PNG:

    xvfb-run -a tools/popup_preview.py 客足 当て やたら -o popup.png
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
from gi.repository import GLib, Gdk, Gsk, Gtk  # noqa: E402

from jitenrt.dictionaries import DictionaryDatabase  # noqa: E402
from jitenrt.overlay import fill_popup_body, popup_lines  # noqa: E402


POPUP_WIDTH = 480
BACKDROP = "#efeff3"


def build_popup(lines) -> Gtk.Widget:
    """ScanOverlay's popup, built by the same code, minus the height cap."""

    popup = Gtk.Frame()
    popup.add_css_class("dictionary-popup")
    popup.set_size_request(POPUP_WIDTH, -1)
    popup.set_halign(Gtk.Align.START)
    popup.set_valign(Gtk.Align.START)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_overlay_scrolling(False)
    scroll.set_propagate_natural_height(True)

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    body.set_margin_top(16)
    body.set_margin_bottom(16)
    body.set_margin_start(16)
    body.set_margin_end(16)
    fill_popup_body(Gtk, body, lines)

    scroll.set_child(body)
    popup.set_child(scroll)
    return popup


def load_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_path(str(ROOT / "data" / "style.css"))
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    backdrop = Gtk.CssProvider()
    backdrop.load_from_string(f".preview-backdrop {{ background: {BACKDROP}; }}")
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), backdrop, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def render(terms: list[str], destination: Path) -> None:
    database = DictionaryDatabase()
    cards = []
    for term in terms:
        result = database.lookup(term)
        if not result.found:
            print(f"No dictionary match for {term!r}", file=sys.stderr)
            continue
        cards.append(build_popup(popup_lines(result)))
    if not cards:
        raise SystemExit("Nothing to render.")

    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
    row.add_css_class("preview-backdrop")
    row.set_margin_top(24)
    row.set_margin_bottom(24)
    row.set_margin_start(24)
    row.set_margin_end(24)
    for card in cards:
        row.append(card)

    window = Gtk.Window()
    window.add_css_class("preview-backdrop")
    window.set_child(row)
    window.present()

    # A presented window still has to run frames before Pango has laid the text
    # out; without this the snapshot comes back empty.
    main = GLib.MainContext.default()
    for _ in range(60):
        while main.pending():
            main.iteration(False)

    width, height = row.get_width(), row.get_height()
    if width <= 1 or height <= 1:
        _, requisition = row.get_preferred_size()
        width, height = requisition.width, requisition.height

    paintable = Gtk.WidgetPaintable.new(row)
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    if node is None:
        raise SystemExit("The widget produced no render node.")

    renderer = Gsk.CairoRenderer()
    renderer.realize(None)
    texture = renderer.render_texture(node, None)
    texture.save_to_png(str(destination))
    renderer.unrealize()
    print(f"wrote {destination} ({width}x{height})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("terms", nargs="+", help="words to look up")
    parser.add_argument("-o", "--output", type=Path, default=Path("popup.png"))
    parsed = parser.parse_args()

    Gtk.init()
    load_css()
    render(parsed.terms, parsed.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
