"""Watch one X display for the trigger key through XInput2 raw events, without
grabbing it. Runs as its own process (`python -m jitenrt.keywatch`), one per display.

Its only output, one line per event: `ready`, `press others=<0|1>`, `release`,
`other` (another key or button, reported only while the trigger is held),
`gone`, `error <message>`. No key identity or timestamp ever leaves this process.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import os
import select
import sys
from dataclasses import dataclass

_GENERIC_EVENT = 35
_XI_RAW_KEY_PRESS = 13
_XI_RAW_KEY_RELEASE = 14
_XI_RAW_BUTTON_PRESS = 15
_XI_ALL_MASTER_DEVICES = 1
_XI_KEY_REPEAT = 1 << 16
# Wheel and horizontal scroll arrive as buttons 4-7; scrolling is not a combination.
_SCROLL_BUTTONS = frozenset({4, 5, 6, 7})
# Button1Mask..Button3Mask; side buttons 8 and 9 have no core mask bit.
_HELD_BUTTON_MASK = (1 << 8) | (1 << 9) | (1 << 10)


@dataclass(frozen=True)
class WatchEvent:
    kind: str
    others_held: bool = False


def parse_line(line: str) -> WatchEvent | None:
    """Read one line of watcher output; None for anything unrecognised."""

    parts = line.split()
    if not parts:
        return None
    kind = parts[0]
    if kind in ("ready", "gone", "error", "release", "other"):
        return WatchEvent(kind)
    if kind == "press" and len(parts) == 2 and parts[1] in ("others=0", "others=1"):
        return WatchEvent(kind, parts[1] == "others=1")
    return None


def keys_held_besides(keymap: bytes, excluded: frozenset[int]) -> bool:
    """True if the XQueryKeymap bitmap has any key down other than `excluded`."""

    for index, byte in enumerate(keymap):
        if not byte:
            continue
        for bit in range(8):
            if byte & (1 << bit) and index * 8 + bit not in excluded:
                return True
    return False


def watcher_command(
    python: str,
    display: str,
    key: str = "Shift_L",
    buttons: bool = True,
) -> list[str]:
    command = [python, "-m", "jitenrt.keywatch", "--display", display, "--key", key]
    if buttons:
        command.append("--buttons")
    return command


class _XIEventMask(ctypes.Structure):
    _fields_ = [
        ("deviceid", ctypes.c_int),
        ("mask_len", ctypes.c_int),
        ("mask", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _XGenericEventCookie(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("extension", ctypes.c_int),
        ("evtype", ctypes.c_int),
        ("cookie", ctypes.c_uint),
        ("data", ctypes.c_void_p),
    ]


class _XIRawEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("extension", ctypes.c_int),
        ("evtype", ctypes.c_int),
        ("time", ctypes.c_ulong),
        ("deviceid", ctypes.c_int),
        ("sourceid", ctypes.c_int),
        ("detail", ctypes.c_int),
        ("flags", ctypes.c_int),
    ]


class _XEvent(ctypes.Union):
    # An XEvent is a union whose largest member is 24 longs.
    _fields_ = [
        ("type", ctypes.c_int),
        ("cookie", _XGenericEventCookie),
        ("pad", ctypes.c_long * 24),
    ]


_IO_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


# Sonames of the libraries GTK itself links, so the AppImage carries them.
SONAMES = {"X11": "libX11.so.6", "Xi": "libXi.so.6"}


def load_library(name: str):
    """dlopen libX11 or libXi, or None. The soname comes first, as only it
    finds the AppImage's bundled copy through LD_LIBRARY_PATH."""

    for candidate in (SONAMES[name], ctypes.util.find_library(name)):
        if not candidate:
            continue
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            continue
    return None


def _libraries():
    xlib, xi = load_library("X11"), load_library("Xi")
    if xlib is None or xi is None:
        return None, None
    pointer, ulong, c_int = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
    for name, arguments, result in (
        ("XOpenDisplay", [ctypes.c_char_p], pointer),
        ("XDefaultRootWindow", [pointer], ulong),
        ("XQueryExtension", [pointer, ctypes.c_char_p] + [ctypes.POINTER(c_int)] * 3, c_int),
        ("XDisplayKeycodes", [pointer, ctypes.POINTER(c_int), ctypes.POINTER(c_int)], c_int),
        ("XkbKeycodeToKeysym", [pointer, ctypes.c_ubyte, c_int, c_int], ulong),
        ("XStringToKeysym", [ctypes.c_char_p], ulong),
        ("XQueryKeymap", [pointer, ctypes.c_char * 32], c_int),
        (
            "XQueryPointer",
            [pointer, ulong, ctypes.POINTER(ulong), ctypes.POINTER(ulong)]
            + [ctypes.POINTER(c_int)] * 4
            + [ctypes.POINTER(ctypes.c_uint)],
            c_int,
        ),
        ("XPending", [pointer], c_int),
        ("XNextEvent", [pointer, ctypes.POINTER(_XEvent)], c_int),
        ("XGetEventData", [pointer, ctypes.POINTER(_XGenericEventCookie)], c_int),
        ("XFreeEventData", [pointer, ctypes.POINTER(_XGenericEventCookie)], None),
        ("XConnectionNumber", [pointer], c_int),
        ("XFlush", [pointer], c_int),
        ("XSetIOErrorHandler", [_IO_ERROR_HANDLER], pointer),
    ):
        function = getattr(xlib, name)
        function.argtypes = arguments
        function.restype = result
    xi.XIQueryVersion.argtypes = [pointer, ctypes.POINTER(c_int), ctypes.POINTER(c_int)]
    xi.XIQueryVersion.restype = c_int
    xi.XISelectEvents.argtypes = [pointer, ulong, ctypes.POINTER(_XIEventMask), c_int]
    xi.XISelectEvents.restype = c_int
    return xlib, xi


def _emit(text: str) -> None:
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        # The service went away; there is no one left to tell.
        os._exit(0)


class _Watcher:
    def __init__(self, xlib, xi, display, key: str, buttons: bool):
        self.xlib = xlib
        self.xi = xi
        self.display = display
        self.buttons = buttons
        self.root = xlib.XDefaultRootWindow(display)
        self.trigger_codes = self._keycodes_for(key)
        # Other input is reported only while this is true.
        self._trigger_held = False

    def _keycodes_for(self, key: str) -> frozenset[int]:
        keysym = self.xlib.XStringToKeysym(key.encode())
        if not keysym:
            raise ValueError(f"unknown key name {key!r}")
        lowest, highest = ctypes.c_int(), ctypes.c_int()
        self.xlib.XDisplayKeycodes(self.display, ctypes.byref(lowest), ctypes.byref(highest))
        codes = frozenset(
            code
            for code in range(lowest.value, highest.value + 1)
            if self.xlib.XkbKeycodeToKeysym(self.display, code, 0, 0) == keysym
        )
        if not codes:
            raise ValueError(f"no keycode produces {key!r} on this display")
        return codes

    def select(self) -> int:
        opcode, event, error = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        if not self.xlib.XQueryExtension(
            self.display, b"XInputExtension", ctypes.byref(opcode), ctypes.byref(event), ctypes.byref(error)
        ):
            raise RuntimeError("the X server has no XInput extension")
        major, minor = ctypes.c_int(2), ctypes.c_int(2)
        if self.xi.XIQueryVersion(self.display, ctypes.byref(major), ctypes.byref(minor)) != 0:
            raise RuntimeError("the X server does not offer XInput 2.2")
        bits = (ctypes.c_ubyte * 4)()
        wanted = [_XI_RAW_KEY_PRESS, _XI_RAW_KEY_RELEASE]
        if self.buttons:
            wanted.append(_XI_RAW_BUTTON_PRESS)
        for bit in wanted:
            bits[bit >> 3] |= 1 << (bit & 7)
        mask = _XIEventMask(_XI_ALL_MASTER_DEVICES, len(bits), bits)
        self.xi.XISelectEvents(self.display, self.root, ctypes.byref(mask), 1)
        self.xlib.XFlush(self.display)
        return opcode.value

    def _keymap(self) -> bytes:
        keymap = (ctypes.c_char * 32)()
        self.xlib.XQueryKeymap(self.display, keymap)
        return bytes(keymap)

    def _trigger_still_down(self) -> bool:
        keymap = self._keymap()
        return any(keymap[code // 8] & (1 << (code % 8)) for code in self.trigger_codes)

    def others_held(self) -> bool:
        if keys_held_besides(self._keymap(), self.trigger_codes):
            return True
        if not self.buttons:
            return False
        root, child = ctypes.c_ulong(), ctypes.c_ulong()
        coordinates = [ctypes.c_int() for _ in range(4)]
        mask = ctypes.c_uint()
        if not self.xlib.XQueryPointer(
            self.display,
            self.root,
            ctypes.byref(root),
            ctypes.byref(child),
            *(ctypes.byref(value) for value in coordinates),
            ctypes.byref(mask),
        ):
            return False
        return bool(mask.value & _HELD_BUTTON_MASK)

    def _other_counts(self) -> bool:
        """Report other input only while the trigger is really down; the keymap
        catches a release this display never saw."""

        if not self._trigger_held:
            return False
        if not self._trigger_still_down():
            self._trigger_held = False
            return False
        return True

    def handle(self, evtype: int, raw: _XIRawEvent) -> None:
        if raw.flags & _XI_KEY_REPEAT:
            return
        is_trigger = evtype != _XI_RAW_BUTTON_PRESS and raw.detail in self.trigger_codes
        if evtype == _XI_RAW_KEY_PRESS and is_trigger:
            self._trigger_held = True
            _emit(f"press others={int(self.others_held())}")
        elif evtype == _XI_RAW_KEY_RELEASE and is_trigger:
            self._trigger_held = False
            _emit("release")
        elif evtype == _XI_RAW_KEY_PRESS or (
            evtype == _XI_RAW_BUTTON_PRESS and raw.detail not in _SCROLL_BUTTONS
        ):
            if self._other_counts():
                _emit("other")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jitenrt.keywatch")
    parser.add_argument("--display", help="X display to watch; defaults to $DISPLAY")
    parser.add_argument("--key", default="Shift_L", help="X keysym name of the trigger")
    parser.add_argument("--buttons", action="store_true", help="also report mouse buttons as 'other'")
    arguments = parser.parse_args(argv)

    xlib, xi = _libraries()
    if xlib is None:
        _emit("error libX11 or libXi is not available")
        return 2
    name = arguments.display or os.environ.get("DISPLAY", "")
    display = xlib.XOpenDisplay(name.encode() if name else None)
    if not display:
        _emit(f"error cannot open display {name!r}")
        return 2

    def io_error(_display) -> int:
        # Xlib exits the process as soon as this returns; say why first.
        _emit("gone")
        return 0

    handler = _IO_ERROR_HANDLER(io_error)
    xlib.XSetIOErrorHandler(handler)
    try:
        watcher = _Watcher(xlib, xi, display, arguments.key, arguments.buttons)
        opcode = watcher.select()
    except (RuntimeError, ValueError) as exc:
        _emit(f"error {exc}")
        return 2
    _emit("ready")

    parent = os.getppid()
    descriptor = xlib.XConnectionNumber(display)
    event = _XEvent()
    while True:
        if not xlib.XPending(display):
            select.select([descriptor], [], [], 1.0)
            if os.getppid() != parent:
                # The service died without stopping us; do not linger.
                return 0
            continue
        xlib.XNextEvent(display, ctypes.byref(event))
        if event.type != _GENERIC_EVENT or event.cookie.extension != opcode:
            continue
        cookie = event.cookie
        if not xlib.XGetEventData(display, ctypes.byref(cookie)):
            continue
        try:
            if cookie.evtype in (_XI_RAW_KEY_PRESS, _XI_RAW_KEY_RELEASE, _XI_RAW_BUTTON_PRESS):
                raw = ctypes.cast(cookie.data, ctypes.POINTER(_XIRawEvent)).contents
                watcher.handle(cookie.evtype, raw)
        finally:
            xlib.XFreeEventData(display, ctypes.byref(cookie))


__all__ = ["WatchEvent", "keys_held_besides", "main", "parse_line", "watcher_command"]


if __name__ == "__main__":
    sys.exit(main())
