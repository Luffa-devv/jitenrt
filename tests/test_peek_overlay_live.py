"""Live mode's "peek" overlay and the "full" scan overlay, for real under Xvfb
(peek_overlay_probe.py)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).parent / "peek_overlay_probe.py"


@pytest.fixture(scope="module")
def probe():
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
    environment.update(GDK_BACKEND="x11", GSK_RENDERER="cairo", PYTHONPATH=str(ROOT / "src"))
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


def test_a_click_on_a_word_locks_its_popup(probe):
    assert probe["lock_unlocked_hover"]["popup"] and not probe["lock_unlocked_hover"]["locked"]
    assert probe["lock_unlocked_hover"]["tooltip"] == "Click a word to lock its popup"
    after = probe["lock_after_click"]
    assert after["locked"] and after["popup"] and after["word"] == "夜空とは"
    assert after["tooltip"] == "Locked - click to unlock"


def test_a_locked_popup_survives_crossing_other_text_and_leaving(probe):
    held = probe["lock_after_moving_away"]
    assert held["locked"] and held["popup"]
    assert held["word"] == "夜空とは", "the hover changed under a lock"


def test_clicking_another_word_moves_the_lock_and_the_same_word_releases_it(probe):
    moved = probe["lock_moved_to_other_word"]
    assert moved["locked"] and moved["word"] == "答えは本当にある"
    again = probe["lock_same_word_again"]
    assert not again["locked"] and again["popup"], "unlocking over the word keeps its popup"


def test_the_lock_icon_toggles_the_lock(probe):
    assert probe["lock_icon_click"]["locked"] is False


def test_clicking_empty_space_unlocks_without_closing_the_peek(probe):
    unlocked = probe["lock_empty_click"]
    assert not unlocked["locked"] and unlocked["mode"] == "hover"
    assert probe["lock_after_empty_click_delay"]["popup"] is False


def test_closing_the_peek_releases_the_lock(probe):
    assert probe["lock_after_close"] is False


def test_the_lock_row_keeps_the_card_on_a_720_screen(probe):
    assert 0 < probe["lock_card_height"] <= 720 - 36


def test_peek_recognises_the_whole_frame_without_a_selection_step(probe):
    assert probe["found_selections"] == [[0, 0, 1280, 720]]
    assert probe["found_before_show"]["hint_visible"] is False
    assert probe["found_before_show"]["cursor"] == "progress"


def test_peek_recognising_shows_only_a_corner_spinner(probe):
    recognising = probe["found_recognising"]
    assert recognising["mode"] == "ocr"
    assert recognising["spinner_visible"] and recognising["spinner_corner"]
    assert recognising["hint_visible"] is False
    assert recognising["cursor"] == "progress"


def test_peek_with_text_says_nothing(probe):
    done = probe["found_done"]
    assert done["mode"] == "hover"
    assert not done["spinner_visible"]
    assert done["hint_visible"] is False


def test_peek_with_no_text_says_so(probe):
    done = probe["empty_done"]
    assert done["hint_visible"] is True
    assert done["hint"] == "No Japanese text found"
    assert probe["empty_chinese_done"]["hint"] == "No Chinese text found"


def test_peek_failure_shows_the_message_alone(probe):
    done = probe["failed_done"]
    assert done["hint_visible"] is True
    assert done["hint"] == "OCR failed: model missing"


def test_a_partial_page_is_hoverable_while_the_spinner_says_more_is_coming(probe):
    partial = probe["partial"]
    assert partial["mode"] == "hover"
    assert partial["spinner_visible"] is True
    assert partial["hint_visible"] is False
    # The pointer was already resting on the line; no move was needed.
    assert probe["partial_highlight"] == "答えは本当にある"


def test_a_line_finishing_above_the_hovered_one_does_not_move_the_highlight(probe):
    assert probe["final"]["spinner_visible"] is False
    assert probe["final_highlight"] == "答えは本当にある"
    # Its index moved from 0 to 1 when the upper line arrived.
    assert probe["partial_key"][0] == 0
    assert probe["final_key"][0] == 1


def test_the_overlay_reports_the_pointer_in_image_coordinates(probe):
    assert probe["pointer_reports"][0] == [300, 430]


def test_one_off_full_scan_is_unchanged(probe):
    assert probe["full_selections"] == [[0, 0, 1280, 720]]
    assert probe["full_before_show"]["hint_visible"] is True
    assert probe["full_before_show"]["cursor"] == "crosshair"
    recognising = probe["full_recognising"]
    assert recognising["hint"].startswith("Recognizing Japanese locally")
    assert recognising["cursor"] == "wait"
    assert not recognising["spinner_corner"]
    assert "Hover text" in probe["full_done"]["hint"]
