"""Drive a real peek overlay's Anki + buttons under Xvfb, against a stand-in
AnkiConnect and a throwaway dictionary; prints JSON for test_anki_popup_live.py."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from PIL import Image  # noqa: E402

from jitenrt.anki import BACK, CARD_CSS, FIELDS, FRONT, NOTE_TYPE  # noqa: E402
from jitenrt.dictionaries import DictionaryDatabase  # noqa: E402
from jitenrt.models import Point, TextRegion  # noqa: E402
from jitenrt.overlay import ScanOverlay  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from gamename_probe import make_game_window  # noqa: E402

WIDTH, HEIGHT = 1280, 720
LINE = "手伝ったお礼に設備を貸して"
TAIL = "もらえばいい。"


def region(text, left, top, right, bottom):
    return TextRegion(
        polygon=(Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom)),
        text=text,
        confidence=0.99,
    )


def dictionary(folder: Path) -> DictionaryDatabase:
    terms = folder / "terms.zip"
    with zipfile.ZipFile(terms, "w") as bundle:
        bundle.writestr("index.json", json.dumps({"title": "Probe Terms", "revision": "1", "format": 3}))
        bundle.writestr(
            "term_bank_1.json",
            json.dumps([["設備", "せつび", "n vs", "vs", 10, ["equipment", "facilities"], 1, ""]], ensure_ascii=False),
        )
    kanji = folder / "kanji.zip"
    with zipfile.ZipFile(kanji, "w") as bundle:
        bundle.writestr("index.json", json.dumps({"title": "Probe Kanji", "revision": "1", "format": 3}))
        bundle.writestr("kanji_bank_1.json", json.dumps([["設", "セツ", "もう.ける", "", ["establish"], {}]], ensure_ascii=False))
    database = DictionaryDatabase(folder / "dictionaries.sqlite3")
    database.import_yomitan(terms)
    database.import_yomitan(kanji)
    return database


class StandIn:
    def __init__(self):
        self.notes: list[dict] = []
        self.media: dict[str, int] = {}

    def answer(self, action, params):
        if action == "deckNames":
            return ["Default", "Mining"]
        if action == "modelNames":
            return [NOTE_TYPE]
        if action == "modelFieldNames":
            return list(FIELDS)
        if action == "modelStyling":
            return {"css": CARD_CSS}
        if action == "modelTemplates":
            return {"Recognise": {"Front": FRONT, "Back": BACK}}
        if action == "findNotes":
            return [
                index for index, note in enumerate(self.notes)
                if f'"Word:{note["fields"]["Word"]}"' in params["query"]
            ]
        if action == "storeMediaFile":
            self.media[params["filename"]] = len(params["data"])
            return params["filename"]
        if action == "addNote":
            self.notes.append(params["note"])
            return len(self.notes)
        raise ValueError(action)


def serve(state: StandIn) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                reply = {"result": state.answer(request["action"], request.get("params", {})), "error": None}
            except Exception as exc:
                reply = {"result": None, "error": str(exc)}
            body = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def labels(widget) -> list[str]:
    found = []
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label):
            found.append(child.get_text())
        found.extend(labels(child))
        child = child.get_next_sibling()
    return found


def main() -> int:
    results: dict[str, object] = {}
    folder = Path(tempfile.mkdtemp())
    database = dictionary(folder)
    state = StandIn()
    server = serve(state)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    # With no Steam in this HOME, the card names the game from the window title.
    game_window = make_game_window(os.environ["DISPLAY"])  # noqa: F841 - keeps the window
    image = Image.new("RGB", (WIDTH, HEIGHT), (20, 20, 28))
    app = Gtk.Application(application_id="io.github.JitenRT.AnkiPopupProbe")
    overlays: dict[str, ScanOverlay] = {}
    plate = region("ハルカゼ", 300, 120, 420, 152)
    line = region(LINE, 100, 200, 100 + 40 * len(LINE), 240)
    tail = region(TAIL, 100, 250, 100 + 40 * len(TAIL), 290)
    on_setsubi = (100 + 40 * 7 + 20, 220)

    def buttons(overlay):
        return [
            {"label": button.get_label(), "sensitive": button.get_sensitive(), "tooltip": button.get_tooltip_text()}
            for button in overlay._anki_buttons
        ]

    def open_overlay():
        overlay = ScanOverlay(
            app, image, database, on_selection=lambda *_: None, selection_mode="peek",
            # The game's window on this probe's own X server, as the press's
            # display would name it in a real peek.
            anki={"deck": "Mining", "url": url, "source": "", "display": os.environ["DISPLAY"]},
        )
        overlay.show()
        overlays["anki"] = overlay
        plain = ScanOverlay(app, image, database, on_selection=lambda *_: None, selection_mode="peek")
        plain.show()
        overlays["plain"] = plain

    def partial():
        overlay = overlays["anki"]
        overlay.update_regions((plate, line), final=False)
        overlay._motion(None, *on_setsubi)
        results["partial_buttons"] = buttons(overlay)

    def final():
        overlay = overlays["anki"]
        overlay.update_regions((plate, line, tail), final=True)
        results["final_buttons"] = buttons(overlay)
        results["final_labels"] = labels(overlay.popup_body)[:3]
        overlay._anki_buttons[0].emit("clicked")
        results["while_adding"] = buttons(overlay)
        plain = overlays["plain"]
        plain.update_regions((plate, line, tail), final=True)
        plain._motion(None, *on_setsubi)
        results["plain_buttons"] = len(plain._anki_buttons)
        results["plain_labels"] = labels(plain.popup_body)[:2]

    def added():
        overlay = overlays["anki"]
        results["after_add"] = buttons(overlay)
        results["notes"] = state.notes
        results["media"] = state.media
        # Away and back: a fresh popup, the same word again.
        overlay._motion(None, 900, 600)

    def again():
        overlay = overlays["anki"]
        overlay._motion(None, *on_setsubi)
        overlay._anki_buttons[0].emit("clicked")

    def duplicate():
        overlay = overlays["anki"]
        results["duplicate"] = buttons(overlay)
        server.shutdown()
        server.server_close()
        overlay._motion(None, 900, 600)

    def closed_anki():
        overlay = overlays["anki"]
        overlay._motion(None, *on_setsubi)
        overlay._anki_buttons[0].emit("clicked")

    def after_closed():
        overlay = overlays["anki"]
        results["anki_closed"] = buttons(overlay)
        results["notes_after_closed"] = len(state.notes)
        for overlay in overlays.values():
            overlay.close()

    steps = [open_overlay, partial, final, added, again, duplicate, closed_anki, after_closed]

    def run_next() -> bool:
        if steps:
            steps.pop(0)()
            return True
        print(json.dumps(results, ensure_ascii=False))
        app.quit()
        return False

    def activate(application):
        application.hold()
        GLib.timeout_add(500, run_next)

    app.connect("activate", activate)
    app.run([sys.argv[0]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
