"""Alerts reach any notification server, with no .desktop file, as critical
(alert_probe.py). Skips without dbus-run-session or GTK."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).parent / "alert_probe.py"


def test_an_alert_is_a_critical_freedesktop_notification(tmp_path):
    if shutil.which("dbus-run-session") is None:
        pytest.skip("dbus-run-session is not installed")
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"GTK 4 is unavailable: {exc}")

    environment = dict(os.environ)
    for name in ("DBUS_SESSION_BUS_ADDRESS", "WAYLAND_DISPLAY", "DISPLAY"):
        environment.pop(name, None)
    environment.update(
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_DATA_HOME=str(tmp_path / "data"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        PYTHONPATH=str(ROOT / "src"),
    )
    completed = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(PROBE)],
        capture_output=True,
        text=True,
        timeout=60,
        env=environment,
        cwd=str(ROOT),
    )
    received = json.loads(completed.stdout.strip().splitlines()[-1])

    assert received == [
        {
            "app": "JitenRT",
            "icon": "dialog-warning",
            "title": "JitenRT could not capture the screen",
            "body": "no frame",
            "urgency": 2,
        }
    ], completed.stderr
