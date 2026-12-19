"""The real key watcher on a private Xvfb, with XTEST input: no grab, no other
key's identity printed, 'gone' when the server dies. Skips without Xvfb, libXtst or libXi."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
# Every line the watcher may ever print once running: no key names, no times.
LINE = re.compile(r"^(ready|gone|press others=[01]|release|other)$")
SHIFT_L, SHIFT_R, LETTER_W = 0xFFE1, 0xFFE2, 0x0077


class _Xvfb:
    def __init__(self):
        if shutil.which("Xvfb") is None:
            pytest.skip("Xvfb is not installed")
        read, write = os.pipe()
        self.process = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write), "-screen", "0", "640x480x24", "-nolisten", "tcp"],
            pass_fds=(write,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(write)
        with os.fdopen(read) as stream:
            number = stream.readline().strip()
        if not number:
            self.process.kill()
            pytest.skip("Xvfb did not report a display")
        self.name = f":{number}"

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)


class _Injector:
    def __init__(self, display_name: str):
        x11, xtst = ctypes.util.find_library("X11"), ctypes.util.find_library("Xtst")
        if not x11 or not xtst:
            pytest.skip("libX11 or libXtst is not available")
        self.xlib = ctypes.CDLL(x11)
        self.xtst = ctypes.CDLL(xtst)
        self.xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.xlib.XOpenDisplay.restype = ctypes.c_void_p
        self.xlib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.xlib.XKeysymToKeycode.restype = ctypes.c_ubyte
        self.xlib.XFlush.argtypes = [ctypes.c_void_p]
        self.xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.display = self.xlib.XOpenDisplay(display_name.encode())
        if not self.display:
            pytest.skip(f"cannot open {display_name}")

    def key(self, keysym: int, down: bool):
        code = self.xlib.XKeysymToKeycode(self.display, keysym)
        self.xtst.XTestFakeKeyEvent(self.display, code, int(down), 0)
        self.xlib.XFlush(self.display)
        time.sleep(0.05)

    def button(self, number: int, down: bool):
        self.xtst.XTestFakeButtonEvent(self.display, number, int(down), 0)
        self.xlib.XFlush(self.display)
        time.sleep(0.05)

    def close(self):
        self.xlib.XCloseDisplay(self.display)


class _Watcher:
    def __init__(self, display_name: str):
        environment = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        self.process = subprocess.Popen(
            [sys.executable, "-m", "jitenrt.keywatch", "--display", display_name, "--buttons"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=environment,
        )
        self.lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line.strip())

    def collect(self, settle: float = 0.4) -> list[str]:
        time.sleep(settle)
        lines = []
        while True:
            try:
                lines.append(self.lines.get_nowait())
            except queue.Empty:
                return lines

    def wait_for(self, wanted: str, timeout: float = 10.0) -> list[str]:
        seen = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self.lines.get(timeout=0.1)
            except queue.Empty:
                continue
            seen.append(line)
            if line == wanted:
                return seen
        pytest.fail(f"watcher never printed {wanted!r}; saw {seen}")

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)


def _kinds(lines: list[str]) -> list[str]:
    return [" ".join(part for part in line.split() if not part.isdigit()) for line in lines]


@pytest.fixture(scope="module")
def session():
    if not ctypes.util.find_library("Xi"):
        pytest.skip("libXi is not available")
    server = _Xvfb()
    watcher = _Watcher(server.name)
    injector = None
    try:
        first = watcher.wait_for("ready")
        if first[-1] != "ready" or len(first) != 1:
            pytest.skip(f"watcher could not start: {first}")
        injector = _Injector(server.name)
        yield server, watcher, injector
    finally:
        if injector is not None:
            injector.close()
        watcher.stop()
        server.stop()


def test_trigger_alone_reports_press_and_release(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    inject.key(SHIFT_L, False)

    assert _kinds(watcher.collect()) == ["press others=0", "release"]


def test_trigger_with_w_already_held_reports_others(session):
    """Sprinting: W is held, then Shift goes down."""

    _server, watcher, inject = session
    inject.key(LETTER_W, True)
    inject.key(SHIFT_L, True)
    inject.key(SHIFT_L, False)
    inject.key(LETTER_W, False)

    # W itself went down before Shift, so it is not reported; the press says so.
    assert _kinds(watcher.collect()) == ["press others=1", "release"]


def test_w_after_the_trigger_is_reported_as_other(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    inject.key(LETTER_W, True)
    inject.key(LETTER_W, False)
    inject.key(SHIFT_L, False)

    assert _kinds(watcher.collect()) == ["press others=0", "other", "release"]


def test_held_mouse_button_counts_as_another_input(session):
    _server, watcher, inject = session
    inject.button(1, True)
    inject.key(SHIFT_L, True)
    inject.key(SHIFT_L, False)
    inject.button(1, False)

    assert _kinds(watcher.collect()) == ["press others=1", "release"]


def test_a_click_while_the_trigger_is_held_is_reported(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    inject.button(1, True)
    inject.button(1, False)
    inject.key(SHIFT_L, False)

    assert _kinds(watcher.collect()) == ["press others=0", "other", "release"]


def test_typing_and_clicking_without_the_trigger_prints_nothing(session):
    """The anonymity guarantee: without Shift held, not even the rhythm leaves."""

    _server, watcher, inject = session
    for keysym in (LETTER_W, 0x0061, 0x0073, 0x0064, 0xFF0D, 0x0020):  # w a s d Return space
        inject.key(keysym, True)
        inject.key(keysym, False)
    inject.button(1, True)
    inject.button(1, False)

    assert watcher.collect() == []


def test_keys_after_the_trigger_is_released_print_nothing(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    inject.key(SHIFT_L, False)
    inject.key(LETTER_W, True)
    inject.key(LETTER_W, False)

    assert _kinds(watcher.collect()) == ["press others=0", "release"]


def test_scrolling_is_not_a_combination(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    inject.button(4, True)
    inject.button(4, False)
    inject.key(SHIFT_L, False)

    assert _kinds(watcher.collect()) == ["press others=0", "release"]


def test_the_other_shift_is_not_the_trigger(session):
    _server, watcher, inject = session
    inject.key(SHIFT_R, True)
    inject.key(SHIFT_R, False)

    assert watcher.collect() == []


def test_output_never_names_another_key(session):
    _server, watcher, inject = session
    inject.key(SHIFT_L, True)
    for keysym in (LETTER_W, 0x0061, 0xFF0D):  # w, a, Return - while Shift is held
        inject.key(keysym, True)
        inject.key(keysym, False)
    inject.key(SHIFT_L, False)

    lines = watcher.collect()
    assert lines == ["press others=0", "other", "other", "other", "release"]
    assert all(LINE.match(line) for line in lines), lines


def test_watcher_says_gone_and_exits_when_the_server_dies():
    """Gamescope's X server disappears whenever the game quits."""

    if not ctypes.util.find_library("Xi"):
        pytest.skip("libXi is not available")
    # A server of its own, so killing it cannot break the shared session.
    server = _Xvfb()
    watcher = _Watcher(server.name)
    try:
        watcher.wait_for("ready")
        server.stop()

        watcher.wait_for("gone")
        assert watcher.process.wait(timeout=10) != 0
    finally:
        watcher.stop()
        server.stop()
