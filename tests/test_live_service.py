"""The real service through a whole live-mode peek on Xvfb with a private bus
(driver: live_service_probe.py). Skips without xvfb-run, dbus-run-session, GTK, libXi or libXtst."""

from __future__ import annotations

import ctypes.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).parent / "live_service_probe.py"


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    for tool in ("xvfb-run", "dbus-run-session"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
    for library in ("X11", "Xi", "Xtst"):
        if not ctypes.util.find_library(library):
            pytest.skip(f"lib{library} is not available")
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"GTK 4 is unavailable: {exc}")

    home = tmp_path_factory.mktemp("live-service")
    environment = dict(os.environ)
    # Never reach the developer's real monitor, bus or settings.
    for name in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "DISPLAY"):
        environment.pop(name, None)
    environment.update(
        GDK_BACKEND="x11",
        GSK_RENDERER="cairo",
        XDG_SESSION_TYPE="x11",
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_STATE_HOME=str(home / "state"),
        PYTHONPATH=str(ROOT / "src"),
    )
    environment.pop("APPIMAGE", None)
    completed = subprocess.run(
        [
            "dbus-run-session", "--",
            "xvfb-run", "-a", "--server-args=-screen 0 1280x720x24",
            sys.executable, str(PROBE),
        ],
        capture_output=True,
        text=True,
        timeout=240,
        env=environment,
        cwd=str(ROOT),
    )
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(f"probe produced no result:\n{completed.stdout[-800:]}\n{completed.stderr[-800:]}")


def _log(run):
    return "\n".join(run["log"])


def test_start_refuses_before_install(run):
    assert run["start_before_install_code"] == 1


def test_start_reports_in_the_terminal_once_live_mode_is_ready(run):
    assert run["service_up"], _log(run)
    assert run["start_code"] == 0, run["start_out"] + _log(run)
    assert "Starting JitenRT with Left Shift as the trigger key" in run["start_out"]
    assert "JitenRT is running. Hold Left Shift over a game to read it." in run["start_out"]
    assert run["watching"], _log(run)
    assert "live mode on: trigger Shift_L" in _log(run)


def test_a_second_start_only_says_so(run):
    assert run["start_again_code"] == 0
    assert "already running" in run["start_again_out"]
    assert _log(run).count("live mode on") == 1, _log(run)


def test_typing_with_shift_neither_peeks_nor_logs(run):
    # Sprinting and capitals, before any peek and after one; the probe runs
    # with debugging on, so this holds at the most verbose level too.
    assert not run["typing_opened"], _log(run)
    assert run["typing_log"] == [], _log(run)
    assert not run["typing_after_peek_opened"], _log(run)
    assert run["typing_after_peek_log"] == [], _log(run)


def test_held_shift_opens_and_release_closes(run):
    assert run["opened"], _log(run)
    assert run["closed"], _log(run)
    assert "peek close: released over the overlay" in _log(run), _log(run)
    # Recognition reports its count and time, never the text it found.
    assert re.search(r"recognised \d+ regions in \d+ ms \(peek\)", _log(run)), _log(run)


def test_no_line_marks_a_trigger_press(run):
    for fragment in ("peek capture", "peek cancel", "recognition cancelled", "overlay-free"):
        assert fragment not in _log(run), _log(run)


def test_live_region_is_drawn_with_the_mouse_and_used_by_the_next_peek(run):
    assert run["region_countdown"], _log(run)
    assert run["region_saved"], _log(run)
    assert re.search(
        r"live region saved: \(100, 100, 900, 500\) on 1280x720, detection runs \d+ of \d+ tiles",
        _log(run),
    ), _log(run)
    assert run["region_peek"], _log(run)
    # The terminal that asked heard the countdown and the result.
    assert run["region_code"] == 0, run["region_out"]
    assert "Switch to the game: the screen is captured in 1 s." in run["region_out"]
    assert "Live region saved: peeks read only this box" in run["region_out"]


def test_stop_switches_live_mode_off_and_quits(run):
    assert run["stop_code"] == 0, _log(run)
    assert "JitenRT stopped." in run["stop_out"]
    assert run["service_exit"] == 0, _log(run)
    assert run["stopped"]
    assert "live mode off" in _log(run)


def test_change_monitor_restarts_the_service_without_the_old_choice(run):
    assert run["change_code"] == 0, run["change_out"]
    output = run["change_out"]
    steps = ("JitenRT stopped.", "will now ask which monitor", "JitenRT is running.")
    assert [step in output for step in steps] == [True] * 3, output
    assert run["change_running"]
    assert run["change_token"] == ""


def test_start_without_a_service_launches_one_in_the_background(run):
    assert run["detached_code"] == 0, run["detached_out"] + run["detached_log"]
    assert "JitenRT is running." in run["detached_out"]
    assert run["detached_running"]
    assert run["detached_stop_code"] == 0
    assert run["detached_stopped"]
    # Its log went to service.log, with the same privacy as the journal.
    assert "live mode on: trigger Shift_L" in run["detached_log"]
    assert "peek capture" not in run["detached_log"]
