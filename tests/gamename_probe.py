"""Make an active window shaped like a Steam game's on $DISPLAY, read it as an
Anki card does, and print what read_window() saw as JSON."""

from __future__ import annotations

import ctypes
import json
import os
import sys

from jitenrt.gamename import read_window
from jitenrt.keywatch import load_library


def make_game_window(display_name: str):
    """Create the window and make it active; returns the open display, which
    must stay open for the window to last."""

    xlib = load_library("X11")
    pointer, ulong = ctypes.c_void_p, ctypes.c_ulong
    xlib.XOpenDisplay.argtypes, xlib.XOpenDisplay.restype = [ctypes.c_char_p], pointer
    xlib.XDefaultRootWindow.argtypes, xlib.XDefaultRootWindow.restype = [pointer], ulong
    xlib.XCreateSimpleWindow.argtypes = [
        pointer, ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ulong, ulong,
    ]
    xlib.XCreateSimpleWindow.restype = ulong
    xlib.XInternAtom.argtypes, xlib.XInternAtom.restype = [pointer, ctypes.c_char_p, ctypes.c_int], ulong
    xlib.XChangeProperty.argtypes = [
        pointer, ulong, ulong, ulong, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
    ]
    xlib.XSync.argtypes = [pointer, ctypes.c_int]

    display = xlib.XOpenDisplay(display_name.encode())
    root = xlib.XDefaultRootWindow(display)
    window = xlib.XCreateSimpleWindow(display, root, 0, 0, 100, 100, 0, 0, 0)

    def atom(name):
        return xlib.XInternAtom(display, name.encode(), False)

    def text(target, name, kind, value: bytes):
        xlib.XChangeProperty(display, target, atom(name), atom(kind), 8, 0, value, len(value))

    def cardinal(target, name, kind, value: int):
        data = (ctypes.c_ulong * 1)(value)
        xlib.XChangeProperty(display, target, atom(name), atom(kind), 32, 0, data, 1)

    text(window, "_NET_WM_NAME", "UTF8_STRING", "Example Quest  ".encode())
    text(window, "WM_CLASS", "STRING", b"steam_app_1234560\0steam_app_1234560\0")
    cardinal(window, "STEAM_GAME", "CARDINAL", 1234560)
    cardinal(root, "_NET_ACTIVE_WINDOW", "WINDOW", window)
    xlib.XSync(display, False)
    return display


if __name__ == "__main__":
    kept = make_game_window(os.environ["DISPLAY"])
    print(json.dumps(read_window(os.environ["DISPLAY"]), ensure_ascii=False))
    sys.exit(0)
