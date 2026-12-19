"""The popup's Anki + buttons on a real overlay under Xvfb (anki_popup_probe.py)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).parent / "anki_popup_probe.py"


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    for tool in ("xvfb-run", "dbus-run-session"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"GTK 4 is unavailable: {exc}")
    environment = dict(os.environ)
    for name in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "XAUTHORITY"):
        environment.pop(name, None)
    # A HOME without Steam, keeping the user's installed packages.
    import site

    environment.update(
        GDK_BACKEND="x11", GSK_RENDERER="cairo", PYTHONPATH=str(ROOT / "src"),
        HOME=str(tmp_path_factory.mktemp("home")), PYTHONUSERBASE=site.getuserbase(),
    )
    completed = subprocess.run(
        [
            "dbus-run-session", "--",
            "xvfb-run", "-a", "--server-args=-screen 0 1280x720x24",
            sys.executable, str(PROBE),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
        cwd=str(ROOT),
    )
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(f"probe produced no result:\n{completed.stdout[-600:]}\n{completed.stderr[-800:]}")


def test_the_card_shows_the_sentence_it_would_take(probe):
    # Both lines of dialogue, not the name plate above them.
    assert probe["final_labels"][0] == "手伝ったお礼に設備を貸してもらえばいい。"


def test_no_card_can_be_made_before_every_line_is_read(probe):
    assert probe["partial_buttons"] == [{"label": "+", "sensitive": False, "tooltip": "Still reading the screen"}]
    assert probe["final_buttons"] == [{"label": "+", "sensitive": True, "tooltip": "Add to Anki"}]


def test_a_word_gets_a_button_and_a_kanji_entry_does_not(probe):
    assert len(probe["final_buttons"]) == 1


def test_one_click_adds_the_card_without_waiting_on_anki(probe):
    assert probe["while_adding"][0]["label"] == "Adding…"
    assert probe["after_add"] == [{"label": "✓ Added", "sensitive": False, "tooltip": 'Added to "Mining"'}]
    (note,) = probe["notes"]
    assert note["deckName"] == "Mining" and note["modelName"] == "JitenRT"
    assert note["fields"]["Word"] == "設備" and note["fields"]["Reading"] == "せつび"
    # Every word but the one learnt has its reading, in Anki's furigana form.
    assert note["fields"]["Sentence"] == " 手伝[てつだ]ったお 礼[れい]に<b>設備</b>を 貸[か]してもらえばいい。"
    assert set(note["fields"]) == {"Word", "Reading", "Meaning", "Different From", "Sentence", "Source"}
    assert note["fields"]["Different From"] == "", "the user's to fill in"
    # The English definitions alone: no part of speech, no dictionary name.
    assert note["fields"]["Meaning"] == "equipment; facilities"
    # Named after the active game window on the peek's X display.
    assert re.fullmatch(r"Example Quest · \d{4}-\d{2}-\d{2}", note["fields"]["Source"]), note["fields"]["Source"]
    assert probe["media"] == {}, "no picture is made"


def test_the_same_word_again_says_it_is_already_there(probe):
    assert probe["duplicate"] == [{"label": "In deck", "sensitive": False, "tooltip": 'Already in "Mining"'}]


def test_with_anki_closed_the_button_says_so_and_can_be_tried_again(probe):
    closed = probe["anki_closed"][0]
    assert closed["label"] == "+ Anki closed" and closed["sensitive"] is True
    assert "AnkiConnect" in closed["tooltip"]
    assert probe["notes_after_closed"] == 1


def test_without_setup_the_popup_is_unchanged(probe):
    assert probe["plain_buttons"] == 0
    assert probe["plain_labels"] == ["せつび", "設備"]
