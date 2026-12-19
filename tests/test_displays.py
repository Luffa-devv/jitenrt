from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from jitenrt.displays import (
    XDisplay,
    desktop_display,
    display_key,
    gamescope_displays,
    watched_displays,
    xwayland_display,
)

MUTTER_COOKIE = "/run/user/1000/.mutter-Xwaylandauth.ENICY3"

# The command lines seen on GNOME 50 with a VN running under gamescope.
DESKTOP_XWAYLAND = [
    "/usr/bin/Xwayland", ":0", "-rootless", "-noreset", "-accessx", "-core",
    "-auth", MUTTER_COOKIE, "-listenfd", "4", "-listenfd", "5",
]
GAMESCOPE_XWAYLAND = [
    "Xwayland", ":2", "-rootless", "-core", "-terminate", "-listenfd", "69",
    "-listenfd", "70", "-displayfd", "74", "-noTouchPointerEmulation",
]
GAMESCOPE = ["gamescope", "-W", "2560", "-H", "1440", "-w", "1920", "-h", "1080", "-f", "--", "steam"]


def fake_proc(root: Path, processes: dict[str, tuple[str, list[str]] | None]) -> Path:
    """Build /proc/<pid>/{comm,cmdline}; None leaves the entry unreadable."""

    for pid, process in processes.items():
        directory = root / pid
        directory.mkdir(parents=True)
        if process is None:
            continue
        comm, arguments = process
        (directory / "comm").write_text(comm + "\n")
        (directory / "cmdline").write_bytes(b"\0".join(a.encode() for a in arguments) + b"\0")
    return root


def only_mutter_cookie_exists(path: str) -> bool:
    return path == MUTTER_COOKIE


def test_display_key_normalises_local_names():
    assert display_key(":2") == ":2"
    assert display_key(":2.0") == ":2"
    assert display_key("unix:2") == ":2"
    assert display_key(":02") == ":2"


def test_display_key_rejects_remote_and_malformed_names():
    for name in ("", "wayland-0", "localhost:10.0", "host:0", ":", ":x"):
        assert display_key(name) is None, name


def test_desktop_display_comes_from_the_environment():
    assert desktop_display({"DISPLAY": ":0", "XAUTHORITY": MUTTER_COOKIE}) == XDisplay(
        ":0", MUTTER_COOKIE, "desktop"
    )
    assert desktop_display({"WAYLAND_DISPLAY": "wayland-0"}) is None


def test_xwayland_command_lines_give_display_and_cookie():
    assert xwayland_display(DESKTOP_XWAYLAND) == (":0", MUTTER_COOKIE)
    assert xwayland_display(GAMESCOPE_XWAYLAND) == (":2", "")


def test_other_command_lines_are_not_xwayland_displays():
    for arguments in (
        [],
        ["Xvfb", ":99", "-screen", "0", "640x480x24"],
        ["/usr/bin/Xwaylandish", ":3"],
        ["Xwayland", "-rootless"],  # no display argument
        ["sleep", ":4"],
    ):
        assert xwayland_display(arguments) is None, arguments
    assert xwayland_display(["Xwayland", ":5", "-auth"]) == (":5", "")


def test_gamescope_game_is_found_from_command_lines(tmp_path):
    """The layout probed live: gamescope's Xwayland reparented to systemd."""

    proc = fake_proc(
        tmp_path,
        {
            "21422": ("Xwayland", DESKTOP_XWAYLAND),
            "117764": ("gamescope", GAMESCOPE),
            "117780": ("Xwayland", GAMESCOPE_XWAYLAND),
            "117970": ("gamescopereaper", ["gamescopereaper", "--", "steam"]),
        },
    )

    found = gamescope_displays(proc, path_exists=only_mutter_cookie_exists)

    assert found == (
        XDisplay(":0", MUTTER_COOKIE, "gamescope"),
        XDisplay(":2", "", "gamescope"),
    )
    assert watched_displays({"DISPLAY": ":0", "XAUTHORITY": MUTTER_COOKIE}, found) == (
        XDisplay(":0", MUTTER_COOKIE, "desktop"),
        XDisplay(":2", "", "gamescope"),
    )


def test_without_gamescope_another_xwayland_is_labelled_nested(tmp_path):
    proc = fake_proc(tmp_path, {"300": ("Xwayland", ["Xwayland", ":3", "-rootless"])})

    assert gamescope_displays(proc) == (XDisplay(":3", "", "nested"),)


def test_a_cookie_file_that_does_not_exist_here_is_dropped(tmp_path):
    proc = fake_proc(tmp_path, {"400": ("Xwayland", ["Xwayland", ":4", "-auth", "/elsewhere/cookie"])})

    assert gamescope_displays(proc, path_exists=lambda _path: False) == (XDisplay(":4", "", "nested"),)


def test_several_servers_come_back_in_display_order(tmp_path):
    proc = fake_proc(
        tmp_path,
        {
            "500": ("Xwayland", ["Xwayland", ":10"]),
            "501": ("Xwayland", ["Xwayland", ":3"]),
            "502": ("Xwayland", ["/usr/bin/Xwayland", "unix:3.0"]),
        },
    )

    assert [display.name for display in gamescope_displays(proc)] == [":3", ":10"]


def test_unreadable_foreign_and_non_xwayland_entries_are_skipped(tmp_path):
    proc = fake_proc(
        tmp_path,
        {
            "600": None,  # exited, or unreadable
            "601": ("Xwayland", ["Xwayland", ":6"]),  # another user's
            "602": ("Xwayland", ["Xwayland", ":7"]),
            "603": ("Xvfb", ["Xvfb", ":99"]),  # a test server, not a game
        },
    )
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "cmdline").write_bytes(b"Xwayland\0:9\0")
    me = os.getuid()

    found = gamescope_displays(proc, uid=me, owner_of=lambda path: me + 1 if path.name == "601" else me)

    assert [display.name for display in found] == [":7"]


def test_missing_proc_finds_nothing(tmp_path):
    assert gamescope_displays(tmp_path / "absent") == ()


def test_watched_displays_without_a_desktop_display():
    displays = watched_displays({}, (XDisplay(":2", "", "gamescope"),))

    assert [display.name for display in displays] == [":2"]


def test_a_real_process_named_xwayland_is_found():
    """Reads the real /proc: a sleeping stand-in whose argv[0] is Xwayland."""

    if not Path("/proc/self/cmdline").exists():
        pytest.skip("no /proc on this system")
    # argv[0] is what identifies Xwayland; Python ignores the extra arguments.
    child = subprocess.Popen(
        ["bash", "-c", 'exec -a Xwayland "$0" -c "import time; time.sleep(30)" :77 -rootless', sys.executable]
    )
    try:
        deadline = time.monotonic() + 5
        found: tuple[XDisplay, ...] = ()
        while time.monotonic() < deadline:
            found = gamescope_displays()
            if any(display.name == ":77" for display in found):
                break
            time.sleep(0.05)
        match = [display for display in found if display.name == ":77"]
        assert match and match[0].xauthority == ""
    finally:
        child.kill()
        child.wait()
