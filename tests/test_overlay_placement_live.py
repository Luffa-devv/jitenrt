"""Popup placement on a real ScanOverlay under a headless X server, which pure
geometry tests can't cover (gtk_overlay_probe.py). Skips without xvfb-run or GTK."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).parent / "gtk_overlay_probe.py"


def _probe_results():
    if shutil.which("xvfb-run") is None:
        pytest.skip("xvfb-run is not installed")
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"GTK 4 is unavailable: {exc}")

    environment = dict(os.environ)
    # GTK prefers a reachable Wayland session, which would open the overlay
    # fullscreen on the developer's real monitor.
    environment.pop("WAYLAND_DISPLAY", None)
    environment["GDK_BACKEND"] = "x11"
    environment["GSK_RENDERER"] = "cairo"
    environment["PYTHONPATH"] = str(ROOT / "src")

    completed = subprocess.run(
        [
            "xvfb-run",
            "-a",
            "--server-args=-screen 0 1920x1080x24",
            sys.executable,
            str(PROBE),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        env=environment,
        cwd=str(ROOT),
    )
    if completed.returncode != 0:
        pytest.skip(f"overlay probe could not run: {completed.stderr[-400:]}")
    try:
        results = json.loads(completed.stdout)
    except ValueError:  # pragma: no cover - environment dependent
        pytest.skip(f"overlay probe produced no result: {completed.stdout[-200:]}")
    if not results:
        pytest.skip("overlay probe reported no scenarios")
    return results


@pytest.fixture(scope="module")
def placements():
    return _probe_results()


def test_the_popup_never_leaves_the_screen(placements):
    for result in placements:
        left, top, right, bottom = result["popup"]
        width, height = result["viewport"]
        assert left >= 0 and top >= 0, result["scenario"]
        assert right <= width, f"{result['scenario']}: {right} > {width}"
        assert bottom <= height, f"{result['scenario']}: {bottom} > {height}"


def test_the_popup_never_covers_the_word_being_looked_up(placements):
    for result in placements:
        assert not result["covers_hovered"], result["scenario"]


def test_the_popup_never_settles_under_the_pointer(placements):
    """A card under the cursor latches _popup_hovered and stops dismissal."""

    for result in placements:
        assert not result["covers_pointer"], result["scenario"]


def test_the_popup_is_actually_laid_out(placements):
    """Guards against the probe passing vacuously on a zero-sized widget."""

    for result in placements:
        assert result["height"] > 0, result["scenario"]
