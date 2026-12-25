from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jitenrt import font_warnings

SRC = str(Path(__file__).resolve().parents[1] / "src")

UNKNOWN_ELEMENT = """\
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>/usr/share/fonts</dir>
  <cachedir prefix="xdg">fontconfig</cachedir>
  <nonsense/>
</fontconfig>
"""

# Stops before the display check; then loads the fonts as GTK would.
COMMAND = """\
import ctypes, sys
from jitenrt import cli, display_check
display_check.check_display = lambda: display_check.DisplayCheck("wayland", True, "Wayland")
cli._display_usable(report=False)
ctypes.CDLL("libfontconfig.so.1").FcInit()
print("still here", file=sys.stderr)
"""


@pytest.fixture
def run(tmp_path):
    try:
        ctypes.CDLL(font_warnings.LIBRARY)
    except OSError:
        pytest.skip("fontconfig is not installed")

    def start(source, configuration=UNKNOWN_ELEMENT, level=0):
        fonts = tmp_path / "fonts.conf"
        fonts.write_text(configuration, encoding="utf-8")
        settings = Path(os.environ["XDG_CONFIG_HOME"]) / "jitenrt" / "config.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"debug": {"level": level}}), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=SRC, FONTCONFIG_FILE=str(fonts))
        result = subprocess.run(
            [sys.executable, "-c", source], env=env, capture_output=True, text=True, timeout=60
        )
        assert result.returncode == 0, result.stderr
        return result.stderr

    return start


def test_warnings_are_hidden_by_default_and_stderr_still_works(run):
    assert run(COMMAND) == "still here\n"


def test_debug_mode_shows_the_warnings(run):
    errors = run(COMMAND, level=1)
    assert "Fontconfig warning:" in errors and "nonsense" in errors


def test_errors_are_passed_on(run):
    errors = run(COMMAND, configuration="<fontconfig><dir>")
    assert "Fontconfig error:" in errors
    assert "Fontconfig warning:" not in errors


def test_a_missing_library_is_ignored():
    font_warnings.load_fonts_quietly("libjitenrt-missing.so.1")
