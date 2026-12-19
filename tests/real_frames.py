"""Real screenshots for the tests that read them, kept out of the repository:
$JITENRT_TEST_FRAMES, else tests/frames/. See docs/internals.md, "Tests"."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

FRAMES = Path(os.environ.get("JITENRT_TEST_FRAMES") or Path(__file__).parent / "frames")


def frame_path(name: str) -> Path:
    """The frame called `name`; skips the calling test when it is missing."""

    path = FRAMES / name
    if not path.is_file():
        pytest.skip(f"test frame {name} is not in {FRAMES}")
    return path


def frame_text(name: str, key: str) -> str:
    """Text the frame shows, from expected.json beside the frames; skips when it is missing."""

    path = FRAMES / "expected.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))[name][key]
    except (OSError, ValueError, KeyError):
        pytest.skip(f"no expected text {key!r} for {name} in {path}")
