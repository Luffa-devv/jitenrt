"""Naming the game an Anki card came from (gamename.py), against a throwaway Steam
folder; the X side runs for real under Xvfb (gamename_probe.py)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from jitenrt import gamename
from jitenrt.gamename import name_of, read_window, steam_app_id, steam_name

ROOT = Path(__file__).resolve().parents[1]
# The window of a game launched through Steam: its title keeps trailing spaces.
GAME_WINDOW = {"title": "Example Quest  ", "class": ["steam_app_1234560", "steam_app_1234560"], "steam_game": 1234560}


@pytest.fixture
def steam(tmp_path):
    """A Steam root whose second library, on another disk, holds the game's manifest."""

    root = tmp_path / "Steam"
    other = tmp_path / "second-disk" / "Games" / "Steam"
    (root / "steamapps").mkdir(parents=True)
    (other / "steamapps").mkdir(parents=True)
    (root / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n'
        f'\t"0"\n\t{{\n\t\t"path"\t\t"{root}"\n\t}}\n'
        f'\t"1"\n\t{{\n\t\t"path"\t\t"{other}"\n\t}}\n}}\n'
    )
    (other / "steamapps" / "appmanifest_1234560.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"1234560"\n\t"name"\t\t"Example Quest: The Long Road"\n'
        '\t"installdir"\t\t"Example Quest"\n}\n'
    )
    return (str(root),)


def test_a_steam_game_is_named_from_its_manifest_in_any_library(steam):
    assert name_of(GAME_WINDOW, steam) == "Example Quest: The Long Road"


def test_the_app_id_comes_from_steam_game_the_class_or_gamescope():
    assert steam_app_id(GAME_WINDOW) == 1234560
    assert steam_app_id({"class": ["steam_app_1234560", "steam_app_1234560"]}) == 1234560
    assert steam_app_id({"gamescope_app": 1234560}) == 1234560
    assert steam_app_id({"title": "Example Quest", "class": ["game.exe"]}) is None


def test_without_a_manifest_the_title_is_used_tidied(tmp_path):
    assert name_of(GAME_WINDOW, (str(tmp_path / "no-steam"),)) == "Example Quest"
    assert name_of({"title": "  Some  Visual Novel \t"}, ()) == "Some Visual Novel"
    assert name_of({}, ()) == ""


def test_escaped_quotes_in_a_manifest_name_are_read(steam):
    library = Path(steam[0]).parent / "second-disk" / "Games" / "Steam" / "steamapps"
    (library / "appmanifest_7.acf").write_text('"AppState"\n{\n\t"name"\t\t"The \\"Quoted\\" Game"\n}\n')
    assert steam_name(7, steam) == 'The "Quoted" Game'


def test_a_server_that_does_not_answer_gives_nothing(monkeypatch):
    def stuck(*_args, **kwargs):
        raise subprocess.TimeoutExpired("python", kwargs.get("timeout"))

    monkeypatch.setattr(gamename.subprocess, "run", stuck)
    assert read_window(":1") == {}
    assert gamename.game_name("") == ""


def test_a_real_x_window_of_a_steam_game_is_read():
    for tool in ("xvfb-run",):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
    environment = dict(os.environ)
    for name in ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY"):
        environment.pop(name, None)
    environment["PYTHONPATH"] = str(ROOT / "src")
    completed = subprocess.run(
        ["xvfb-run", "-a", sys.executable, str(Path(__file__).parent / "gamename_probe.py")],
        capture_output=True, text=True, timeout=60, env=environment, cwd=str(ROOT),
    )
    try:
        seen = json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(f"probe produced no result:\n{completed.stdout[-400:]}\n{completed.stderr[-600:]}")
    assert seen == GAME_WINDOW
