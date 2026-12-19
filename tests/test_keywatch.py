from __future__ import annotations

from types import SimpleNamespace

from jitenrt import keywatch
from jitenrt.keywatch import WatchEvent, keys_held_besides, parse_line, watcher_command

SHIFT_CODE, W_CODE = 50, 25
KEY_PRESS, KEY_RELEASE, BUTTON_PRESS = 13, 14, 15


def handler(monkeypatch, held_codes):
    """A watcher with no X server: the keymap says `held_codes` are down."""

    lines = []
    monkeypatch.setattr(keywatch, "_emit", lines.append)
    watcher = keywatch._Watcher.__new__(keywatch._Watcher)
    watcher.trigger_codes = frozenset({SHIFT_CODE})
    watcher.buttons = False
    watcher._trigger_held = False

    def keymap():
        bitmap = bytearray(32)
        for code in held_codes:
            bitmap[code // 8] |= 1 << (code % 8)
        return bytes(bitmap)

    watcher._keymap = keymap
    return watcher, lines


def raw(detail, flags=0):
    return SimpleNamespace(detail=detail, flags=flags)


def test_a_missed_trigger_release_does_not_leave_typing_reported(monkeypatch):
    """Shift let go while a Wayland window had focus: this display never saw it."""

    held = {SHIFT_CODE}
    watcher, lines = handler(monkeypatch, held)
    watcher.handle(KEY_PRESS, raw(SHIFT_CODE))
    watcher.handle(KEY_PRESS, raw(W_CODE))
    held.clear()  # released elsewhere; no release event arrives here

    for _ in range(3):
        watcher.handle(KEY_PRESS, raw(W_CODE))

    assert lines == ["press others=0", "other"]
    assert not watcher._trigger_held


def test_key_repeat_is_never_reported(monkeypatch):
    watcher, lines = handler(monkeypatch, {SHIFT_CODE})
    watcher.handle(KEY_PRESS, raw(SHIFT_CODE))
    watcher.handle(KEY_PRESS, raw(W_CODE, flags=1 << 16))

    assert lines == ["press others=0"]


def test_parse_line_reads_every_event_kind():
    assert parse_line("ready\n") == WatchEvent("ready")
    assert parse_line("gone") == WatchEvent("gone")
    assert parse_line("error cannot open display ':9'") == WatchEvent("error")
    assert parse_line("press others=0") == WatchEvent("press", False)
    assert parse_line("press others=1\n") == WatchEvent("press", True)
    assert parse_line("release") == WatchEvent("release")
    assert parse_line("other") == WatchEvent("other")


def test_parse_line_rejects_garbage():
    for line in (
        "", "   ", "press", "press soon", "press others=2", "press 1234 others=0",
        "keydown 12", "XIO: fatal IO error",
    ):
        assert parse_line(line) is None, line


def test_only_presses_carry_others_held():
    assert parse_line("release others=1") == WatchEvent("release", False)


def test_keymap_bitmap_ignores_the_trigger_key():
    keymap = bytearray(32)
    keymap[50 // 8] |= 1 << (50 % 8)  # Shift_L on a usual layout

    assert not keys_held_besides(bytes(keymap), frozenset({50}))

    keymap[25 // 8] |= 1 << (25 % 8)  # W
    assert keys_held_besides(bytes(keymap), frozenset({50}))


def test_empty_keymap_holds_nothing():
    assert not keys_held_besides(bytes(32), frozenset())


def test_watcher_command_runs_the_module_for_one_display():
    command = watcher_command("/venv/bin/python", ":2", key="Shift_L", buttons=True)

    assert command == [
        "/venv/bin/python", "-m", "jitenrt.keywatch",
        "--display", ":2", "--key", "Shift_L", "--buttons",
    ]
    assert "--buttons" not in watcher_command("python", ":0", buttons=False)


def test_libraries_load_by_soname_where_ldconfig_knows_nothing(monkeypatch):
    """Inside the AppImage the host's ldconfig cache may lack libXi."""

    import ctypes.util

    import pytest

    if keywatch.load_library("Xi") is None:
        pytest.skip("libXi is not installed here")
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: None)

    assert keywatch.load_library("X11") is not None
    assert keywatch.load_library("Xi") is not None
